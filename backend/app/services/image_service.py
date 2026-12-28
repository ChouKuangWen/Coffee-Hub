"""圖片登記、二次授權與延遲清理；不立即補償刪除任何舊圖。"""
import hashlib
import json
import re
import logging
import os
import threading
from urllib.parse import urlsplit
from datetime import datetime, timedelta, timezone
from io import BytesIO
from uuid import uuid4
from types import SimpleNamespace
from PIL import Image, ImageOps, UnidentifiedImageError
from fastapi import HTTPException
from starlette.concurrency import run_in_threadpool
from sqlalchemy import select, or_, func
from app.core.config import settings
from app.core.gcp_storage import gcs_storage
from app.core.local_image_storage import LocalImageStorage
from app.models.image_asset import ImageAsset
from app.models.audit_log import AuditLog
from app.models.products import Products
from app.services.audit_log_service import record_required_action, rollback_audit
from app.services.maintenance_service import protected

MAX_BYTES = 5 * 1024 * 1024
FORMATS = {"JPEG": ("image/jpeg", "jpg"), "PNG": ("image/png", "png"), "WEBP": ("image/webp", "webp")}
# A 20 MP decode creates several pixel buffers. Do not allow the thread pool
# to multiply those allocations; reject excess work instead of retaining a queue.
_decode_slot = threading.BoundedSemaphore(1)


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _grace():
    return timedelta(days=max(30, getattr(settings, "IMAGE_CLEANUP_GRACE_DAYS", 30)))


def _retry():
    return timedelta(hours=max(24, getattr(settings, "IMAGE_CLEANUP_RETRY_HOURS", 24)))


def _after(delay):
    deadline = _now() + delay
    # MySQL DATETIME 預設只保存整秒，向上取整才能保證至少完整安全期。
    return deadline.replace(microsecond=0) + timedelta(seconds=bool(deadline.microsecond))


def _scope():
    bucket = getattr(settings, "GCS_IMAGE_BUCKET", "")
    environment = getattr(settings, "APP_ENV", "")
    if (not getattr(settings, "IMAGE_STORAGE_ENABLED", False)
            or not re.fullmatch(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]", bucket)
            or not re.fullmatch(r"[a-z0-9_-]{1,30}", environment)):
        raise HTTPException(status_code=503, detail="圖片儲存尚未設定獨立環境與 bucket")
    return bucket, environment, f"coffeehub-managed/{environment}/"


def _storage():
    backend = getattr(settings, "IMAGE_STORAGE_BACKEND", "gcs")
    if backend == "gcs":
        bucket, environment, prefix = _scope()
        return backend, bucket, bucket, environment, prefix, None
    scope = getattr(settings, "IMAGE_STORAGE_SCOPE", "")
    environment = getattr(settings, "APP_ENV", "")
    if (backend != "local" or not getattr(settings, "IMAGE_STORAGE_ENABLED", False)
            or not re.fullmatch(r"[a-z0-9_-]{1,100}", scope)
            or not re.fullmatch(r"[a-z0-9_-]{1,30}", environment)):
        raise HTTPException(status_code=503, detail="圖片儲存設定尚未完成")
    try:
        local = LocalImageStorage(getattr(settings, "IMAGE_ROOT", ""))
    except (ValueError, OSError):
        raise HTTPException(status_code=503, detail="圖片儲存目錄不可用")
    return backend, scope, None, environment, f"coffeehub-managed/{environment}/{scope}/", local


def _matches(asset, context):
    backend, scope, bucket, environment, prefix, _ = context
    return (asset.storage_backend == backend and asset.storage_scope == scope
            and asset.bucket == bucket and asset.environment == environment
            and bool(re.fullmatch(re.escape(prefix) + str(asset.product_id)
                     + r"/[a-f0-9-]{36}\.(jpg|png|webp)", asset.object_name))
            and (backend != "local" or asset.generation is None)
            and asset.public_url == (f"/media/{asset.object_name}" if backend == "local"
                                    else f"{_public_image_base()}/{bucket}/{asset.object_name}"))


def _public_image_base():
    base = getattr(settings, "GCS_IMAGE_PUBLIC_BASE_URL", "").rstrip("/")
    if base:
        parsed = urlsplit(base)
        if (getattr(settings, "APP_ENV", "") != "test"
                or not os.getenv("STORAGE_EMULATOR_HOST")
                or parsed.scheme not in ("http", "https")
                or parsed.hostname not in ("localhost", "127.0.0.1", "::1")
                or parsed.username or parsed.password or parsed.query or parsed.fragment):
            raise HTTPException(status_code=503, detail="模擬圖片網址僅允許隔離測試的本機介面")
        return base
    if os.getenv("STORAGE_EMULATOR_HOST"):
        raise HTTPException(status_code=503, detail="模擬圖片儲存必須設定本機預覽網址")
    return "https://storage.googleapis.com"


def normalize_image(contents, declared_type):
    if not _decode_slot.acquire(blocking=False):
        raise HTTPException(status_code=503, detail="圖片處理暫時繁忙，請稍後重試")
    try:
        return _normalize_image(contents, declared_type)
    finally:
        _decode_slot.release()


def _normalize_image(contents, declared_type):
    if len(contents) > MAX_BYTES:
        raise HTTPException(status_code=413, detail="單張圖片不得超過 5 MiB")
    try:
        with Image.open(BytesIO(contents), formats=list(FORMATS)) as image:
            image_format = image.format
            mime, extension = FORMATS[image_format]
            if declared_type != mime:
                raise HTTPException(status_code=415, detail="宣告格式與圖片實際內容不一致")
            width, height = image.size
            if (max(width, height) > min(8192, getattr(settings, "IMAGE_MAX_DIMENSION", 8192))
                    or width * height > min(20_000_000, getattr(settings, "IMAGE_MAX_PIXELS", 20_000_000))):
                raise HTTPException(status_code=413, detail="圖片像素超過允許上限")
            if getattr(image, "n_frames", 1) != 1 or getattr(image, "is_animated", False):
                raise HTTPException(status_code=415, detail="不支援動畫或多頁圖片")
            image.verify()
        with Image.open(BytesIO(contents), formats=list(FORMATS)) as image:
            image.load()
            rotated = ImageOps.exif_transpose(image)
            mode = "RGB" if image_format == "JPEG" else "RGBA"
            converted = rotated.convert(mode)
            # 從像素建立全新影像，避免 EXIF／XMP／註解等非必要資料隨 copy 留下。
            clean = Image.frombytes(mode, converted.size, converted.tobytes())
            output = BytesIO()
            clean.save(output, format=image_format)
            normalized = output.getvalue()
            if len(normalized) > MAX_BYTES:
                raise HTTPException(status_code=413, detail="清理後圖片超過 5 MiB")
            return normalized, mime, extension, clean.width, clean.height
    except HTTPException:
        raise
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        raise HTTPException(status_code=415, detail="圖片內容損毀或不是支援的格式")


def image_urls(product):
    return set(([product.main_image] if product.main_image else []) + (product.sub_images or []))


async def _audit(db, request, actor_id, action, product_id, before=None, after=None, status="SUCCESS"):
    await record_required_action(db, request, user_id=actor_id, category="IMAGE", target_type="PRODUCT",
        action=action, target_id=product_id, before_data=before, after_data=after, status=status)


async def _inspect_cleanup_object(asset, context, *, recovery):
    """NotFound is recovery only after a previously committed delete intent."""
    backend, _, bucket, _, _, local = context
    if local:
        actual = await run_in_threadpool(local.inspect_object, asset.object_name)
        if actual is None:
            if not recovery:
                raise ValueError('IMAGE_OBJECT_MISSING_WITHOUT_INTENT')
        elif actual != asset.content_sha256:
            raise ValueError('IMAGE_IDENTITY_MISMATCH')
    else:
        actual = await run_in_threadpool(gcs_storage.inspect_object, bucket, asset.object_name)
        if actual is None:
            if not recovery:
                raise ValueError('IMAGE_OBJECT_MISSING_WITHOUT_INTENT')
        elif (actual['held'] or actual['metadata'].get('coffeehub_image_id') != asset.image_id
                or actual['metadata'].get('sha256') != asset.content_sha256
                or actual['generation'] != asset.generation):
            raise ValueError('REMOTE_HOLD_OR_IDENTITY_MISMATCH')


async def _upload_unconfirmed(db, request, actor, product_id, image_id):
    # This only annotates the already-persisted intent; it never grants access or
    # schedules an unapproved orphan deletion, even if the Session was revoked.
    logging.getLogger(__name__).warning("Image upload requires reconciliation image_id=%s", image_id)
    try:
        asset = (await db.execute(select(ImageAsset).where(ImageAsset.image_id == image_id,
            ImageAsset.product_id == product_id, ImageAsset.uploaded_by == actor.user_id)
            .with_for_update().execution_options(populate_existing=True))).scalar_one_or_none()
        if asset and asset.state == "uploading":
            asset.last_error = "UPLOAD_UNCONFIRMED"
            await _audit(db, request, actor.user_id, "IMAGE_UPLOAD_UNCONFIRMED", product_id,
                         after={"image_id": image_id}, status="FAILED")
            await db.commit()
        else:
            await db.rollback()
    except Exception:
        await db.rollback()
        logging.getLogger(__name__).error("Image upload reconciliation record unavailable image_id=%s", image_id)


async def synchronize_product_images(db, request, actor, product, before_urls, before_layout=None):
    urls = ([product.main_image] if product.main_image else []) + (product.sub_images or [])
    if len(product.sub_images or []) > 3 or len(urls) != len(set(urls)):
        raise HTTPException(status_code=422, detail="最多 1 張主圖及 3 張不重複副圖")
    after_urls = set(urls)
    after_layout = [product.main_image, product.sub_images or []]
    if before_urls == after_urls and before_layout == after_layout:
        return
    # 所有關聯與清理以圖片列鎖序列化。舊未登記 URL 只能留在原商品，不自動刪除。
    assets = (await db.execute(select(ImageAsset).where(ImageAsset.public_url.in_(before_urls | after_urls))
        .order_by(ImageAsset.image_id).with_for_update().execution_options(populate_existing=True))).scalars().all()
    by_url = {asset.public_url: asset for asset in assets}
    for url in after_urls:
        asset = by_url.get(url)
        if not asset and url in before_urls:
            continue  # Existing unmanaged URLs may remain, but cannot be newly added.
        if (not asset or asset.product_id != product.product_id or asset.state != "ready"
                or not _matches(asset, _storage())):
            raise HTTPException(status_code=409, detail="只能關聯本商品已完成驗證上傳的圖片")
    added, removed = [], []
    for asset in assets:
        if asset.public_url in after_urls:
            if asset.state != "ready":
                raise HTTPException(status_code=409, detail="圖片尚未完成上傳或已進入清理")
            asset.cleanup_after = None
            asset.last_error = None
            added.append(asset.image_id)
        elif asset.public_url in before_urls:
            asset.cleanup_after = _after(_grace())
            removed.append(asset.image_id)
    await _audit(db, request, actor.user_id, "IMAGE_ASSOCIATE", product.product_id,
        before={"count": len(before_urls), "layout_hash": hashlib.sha256(json.dumps(before_layout).encode()).hexdigest()},
        after={"count": len(after_urls), "layout_hash": hashlib.sha256(json.dumps(after_layout).encode()).hexdigest(),
               "image_ids": added, "cleanup_candidates": removed})


@protected
async def upload_product_image(db, request, actor, product_id, contents, declared_type):
    from app.services.product_service import _locked_product
    context = _storage()
    backend, scope, bucket, environment, prefix, local = context
    actor = SimpleNamespace(user_id=actor.user_id, role_id=actor.role_id)
    # 在解碼及雲端操作之前檢查商品所有權。
    try:
        await _locked_product(db, request, actor, product_id)
        normalized, mime, extension, width, height = await run_in_threadpool(normalize_image, contents, declared_type)
        image_id = str(uuid4())
        object_name = f"{prefix}{product_id}/{image_id}.{extension}"
        asset = ImageAsset(image_id=image_id, product_id=product_id, uploaded_by=actor.user_id,
            environment=environment, storage_backend=backend, storage_scope=scope,
            bucket=bucket, object_name=object_name,
            public_url=(f"/media/{object_name}" if local else f"{_public_image_base()}/{bucket}/{object_name}"),
            content_sha256=hashlib.sha256(normalized).hexdigest(), content_type=mime,
            size_bytes=len(normalized), width=width, height=height, cleanup_after=None)
        content_hash = asset.content_sha256
        db.add(asset)
        await _audit(db, request, actor.user_id, "IMAGE_UPLOAD_INTENT", product_id,
            after={"image_id": image_id, "size_bytes": len(normalized)})
        await db.commit()
    except HTTPException:
        await db.rollback()
        raise
    except Exception:
        await db.rollback()
        raise HTTPException(status_code=503, detail="圖片上傳紀錄暫時無法保存，請稍後重試")
    # 意圖先提交。即使儲存成功但回應／DB 失敗，仍有可追蹤紀錄；
    # 未曾引用的圖片不自動套用解除引用後 30 天的清理條件。
    try:
        if local:
            await run_in_threadpool(local.upload_bytes, object_name, normalized)
            generation = None
        else:
            generation = await run_in_threadpool(gcs_storage.upload_bytes, bucket, object_name,
                normalized, mime, image_id, content_hash)
        await _locked_product(db, request, actor, product_id)
        asset = (await db.execute(select(ImageAsset).where(ImageAsset.image_id == image_id)
            .with_for_update().execution_options(populate_existing=True))).scalar_one()
        if asset.state != "uploading" or not _matches(asset, context) or _storage()[:5] != context[:5]:
            raise HTTPException(status_code=409, detail="上傳已進入其他處理狀態")
        asset.generation = int(generation) if generation is not None else None
        asset.state = "ready"
        await _audit(db, request, actor.user_id, "IMAGE_UPLOAD_READY", product_id,
            after={"image_id": image_id})
        response = {"message": "圖片已上傳，儲存商品後才完成關聯", "image_url": asset.public_url,
                    "filename": f"{image_id}.{extension}", "image_id": image_id}
        await db.commit()
        return response
    except HTTPException:
        await db.rollback()
        await _upload_unconfirmed(db, request, actor, product_id, image_id)
        raise
    except Exception:
        await db.rollback()
        await _upload_unconfirmed(db, request, actor, product_id, image_id)
        raise HTTPException(status_code=503, detail="上傳未確認，原圖片未變更；上傳意圖已保留供追查")


@protected
async def process_image_cleanup(db, request, actor, dry_run=True, limit=10):
    from app.services.product_service import _locked_product
    if actor.role_id != 1:
        raise HTTPException(status_code=403, detail="僅 Admin 可執行圖片清理")
    # rollback 會使 ORM 欄位過期；後續每筆仍由 _locked_product 重查帳號及版本。
    actor = SimpleNamespace(user_id=actor.user_id, role_id=actor.role_id)
    context = _storage()
    backend, scope, bucket, environment, prefix, local = context
    if not dry_run and not getattr(settings, "IMAGE_DELETE_ENABLED", False):
        raise HTTPException(status_code=403, detail="實際圖片刪除預設關閉")
    # Even an empty dry-run must revalidate the current Admin Session.
    from app.services.product_service import _lock_active_actor
    current = await _lock_active_actor(db, request, actor)
    if current.role_id != 1:
        raise HTTPException(status_code=403, detail="僅 Admin 可執行圖片清理")
    ids = (await db.execute(select(ImageAsset.image_id).where(ImageAsset.bucket == bucket,
        ImageAsset.storage_backend == backend, ImageAsset.storage_scope == scope,
        ImageAsset.environment == environment, ImageAsset.cleanup_after <= _now(),
        ImageAsset.state.in_(["ready", "deleting"]), ImageAsset.is_held.is_(False))
        .order_by(ImageAsset.cleanup_after, ImageAsset.image_id).limit(limit))).scalars().all()
    # 清除前置查詢的快照；後續逐筆重新授權與鎖定。
    await db.rollback()
    result = {"dry_run": dry_run, "candidates": len(ids), "deleted": 0, "skipped": 0, "failed": 0}
    actor_id = actor.user_id
    for image_id in ids:
        asset = None
        intent_saved = False
        try:
            product_id = (await db.execute(select(ImageAsset.product_id).where(ImageAsset.image_id == image_id))).scalar_one()
            await _locked_product(db, request, actor, product_id)
            asset = (await db.execute(select(ImageAsset).where(ImageAsset.image_id == image_id)
                .with_for_update().execution_options(populate_existing=True))).scalar_one()
            if (asset.is_held or asset.cleanup_after is None or asset.cleanup_after > _now()
                    or asset.state not in ("ready", "deleting") or not _matches(asset, context)
                    or (backend == "gcs" and (asset.generation is None or asset.generation <= 0))):
                result["skipped"] += 1
                await db.rollback()
                continue
            # Legacy deadlines and never-associated uploads are not deletion authority.
            detached_at = (await db.execute(select(func.max(AuditLog.created_at)).where(
                AuditLog.category == "IMAGE", AuditLog.action == "IMAGE_ASSOCIATE",
                AuditLog.status == "SUCCESS", func.json_contains(
                    func.json_extract(AuditLog.after_data, '$.cleanup_candidates'), json.dumps(image_id)) == 1
            ))).scalar_one()
            if detached_at is None or detached_at + _grace() > _now():
                result["skipped"] += 1
                await db.rollback()
                continue
            # current read，包括下架商品；不可僅依候選標記判斷引用。
            references = (await db.execute(select(Products.product_id)
                .where(or_(Products.main_image == asset.public_url,
                    func.json_contains(Products.sub_images, json.dumps(asset.public_url)) == 1))
                .order_by(Products.product_id).with_for_update())).scalars().all()
            if references:
                if dry_run:
                    result["skipped"] += 1
                    await db.rollback()
                    continue
                asset.state = "ready" if asset.state != "uploading" else asset.state
                asset.cleanup_after = None
                await _audit(db, request, actor_id, "IMAGE_CLEANUP_REFERENCED", product_id,
                    after={"image_id": image_id})
                await db.commit()
                result["skipped"] += 1
                continue
            if dry_run:
                await db.rollback()
                continue
            recovery = False
            if asset.state == 'deleting':
                prior_intent = (await db.execute(select(AuditLog.id).where(
                    AuditLog.category == 'IMAGE', AuditLog.action == 'IMAGE_DELETE_INTENT',
                    AuditLog.target_type == 'PRODUCT', AuditLog.target_id == str(product_id),
                    AuditLog.status == 'SUCCESS', AuditLog.created_at >= detached_at,
                    func.json_unquote(func.json_extract(AuditLog.after_data, '$.image_id')) == image_id)
                    .limit(1))).scalar_one_or_none()
                if prior_intent is None:
                    raise ValueError('IMAGE_DELETE_INTENT_REQUIRED')
                recovery = True
            await _inspect_cleanup_object(asset, context, recovery=recovery)
            asset.state = "deleting"
            asset.cleanup_attempts += 1
            asset.cleanup_after = _after(_retry())
            asset.last_error = None
            expected_generation, expected_hash = asset.generation, asset.content_sha256
            object_name = asset.object_name
            await _audit(db, request, actor_id, "IMAGE_DELETE_INTENT", product_id, after={"image_id": image_id})
            await db.commit()
            intent_saved = True
            # The durable intent survives failures, but its Commit released the
            # authorization/hold locks. Reacquire and keep them through storage
            # deletion and finalization, so a new hold or revoked Admin wins
            # before deletion rather than being noticed only afterwards.
            await _locked_product(db, request, actor, product_id)
            asset = (await db.execute(select(ImageAsset).where(ImageAsset.image_id == image_id)
                .with_for_update().execution_options(populate_existing=True))).scalar_one()
            if asset.state != "deleting" or asset.is_held or not _matches(asset, context):
                result["skipped"] += 1
                await db.rollback()
                continue
            if (asset.object_name != object_name or asset.content_sha256 != expected_hash
                    or asset.generation != expected_generation):
                raise ValueError("ASSET_IDENTITY_CHANGED")
            references = (await db.execute(select(Products.product_id)
                .where(or_(Products.main_image == asset.public_url,
                    func.json_contains(Products.sub_images, json.dumps(asset.public_url)) == 1))
                .order_by(Products.product_id).with_for_update())).scalars().all()
            if references:
                asset.state = "ready"
                asset.cleanup_after = None
                await _audit(db, request, actor_id, "IMAGE_CLEANUP_REFERENCED", product_id,
                    after={"image_id": image_id})
                await db.commit()
                result["skipped"] += 1
                continue
            if local:
                await run_in_threadpool(local.delete_object, object_name, expected_hash)
                remote = None
            else:
                remote = await run_in_threadpool(gcs_storage.inspect_object, bucket, object_name)
            if remote:
                if (remote["held"] or remote["metadata"].get("coffeehub_image_id") != image_id
                        or remote["metadata"].get("sha256") != expected_hash
                        or (expected_generation is not None and remote["generation"] != expected_generation)):
                    raise ValueError("REMOTE_HOLD_OR_IDENTITY_MISMATCH")
                await run_in_threadpool(gcs_storage.delete_generation, bucket, object_name, remote["generation"])
            # 遠端刪除成功但本次 DB 失敗時，deleting 意圖仍保存，重試可由 NotFound 完成。
            asset.state = "deleted"
            asset.cleanup_after = None
            asset.last_error = None
            await _audit(db, request, actor_id, "IMAGE_DELETE_COMPLETE", product_id, after={"image_id": image_id})
            await db.commit()
            result["deleted"] += 1
        except HTTPException:
            if not await rollback_audit(db):
                raise HTTPException(status_code=503, detail='圖片清理狀態暫時無法確認') from None
            raise
        except Exception as exc:
            if not await rollback_audit(db):
                raise HTTPException(status_code=503, detail='圖片清理狀態暫時無法確認') from None
            result["failed"] += 1
            logging.getLogger(__name__).warning("Image cleanup retry required (%s)", type(exc).__name__)
            # 意圖已持久保存；只記錄固定錯誤碼，不輸出 GCS 憑證／例外細節。
            try:
                asset = (await db.execute(select(ImageAsset).where(ImageAsset.image_id == image_id)
                    .with_for_update().execution_options(populate_existing=True))).scalar_one()
                asset.last_error = "CLEANUP_RETRY_REQUIRED"
                asset.cleanup_after = _after(_retry())
                if not intent_saved:
                    asset.cleanup_attempts += 1
                await _audit(db, request, actor_id, "IMAGE_DELETE_RETRY", asset.product_id,
                    after={"image_id": image_id}, status="FAILED")
                await db.commit()
            except Exception as retry_exc:
                await rollback_audit(db)
                logging.getLogger(__name__).error("Image cleanup retry persistence failed (%s)", type(retry_exc).__name__)
    return result
