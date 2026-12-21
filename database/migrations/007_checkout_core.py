"""Additive checkout migration. Default: read-only preflight.

Use backend's Python and COFFEEHUB_MIGRATION_URL. Applying requires
--apply --maintenance-confirmed --backup-confirmed. MySQL DDL auto-commits;
rerun after interruption. Rollback means disabling checkout and retaining
new columns/records, never dropping historical orders or receipt evidence.
"""
import argparse
import asyncio
import json
import os
import re
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

VERSION = '007_checkout_core'
COLUMNS = {
    'seller_id': 'INT NULL', 'buyer_username': 'VARCHAR(50) NULL',
    'recipient_name': 'VARCHAR(50) NULL', 'recipient_phone': 'VARCHAR(20) NULL',
    'recipient_address': 'VARCHAR(255) NULL', 'checkout_fingerprint_version': 'VARCHAR(40) NULL',
    'terminal_at': 'DATETIME(6) NULL', 'recipient_cleared_at': 'DATETIME(6) NULL',
    'recipient_hold': 'BOOLEAN NOT NULL DEFAULT 0', 'recipient_hold_ref': 'VARCHAR(100) NULL',
}
INDEXES = {
    'uq_orders_checkout': ('UNIQUE', ['user_id', 'checkout_key']),
    'ix_orders_seller_created': ('INDEX', ['seller_id', 'created_at', 'order_id']),
    'ix_orders_buyer_created': ('INDEX', ['user_id', 'created_at', 'order_id']),
    'ix_orders_recipient_terminal': ('INDEX', ['status', 'terminal_at', 'recipient_cleared_at']),
}
STOCK_DDL = """CREATE TABLE stock_movements (
 movement_id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
 order_id INT NOT NULL, order_item_id INT NOT NULL, product_id INT NOT NULL,
 kind VARCHAR(10) NOT NULL, quantity INT NOT NULL, actor_id INT NOT NULL,
 evidence_ref VARCHAR(100) NULL, created_at DATETIME(6) NOT NULL,
 CONSTRAINT uq_stock_item_kind UNIQUE(order_item_id,kind),
 INDEX ix_stock_order_movement(order_id,movement_id),
 CONSTRAINT ck_stock_kind CHECK(kind IN ('DEDUCT','RETURN')),
 CONSTRAINT ck_stock_quantity CHECK(quantity>0),
 FOREIGN KEY(order_id) REFERENCES orders(order_id) ON DELETE RESTRICT,
 FOREIGN KEY(order_item_id) REFERENCES order_items(order_item_id) ON DELETE RESTRICT,
 FOREIGN KEY(product_id) REFERENCES products(product_id) ON DELETE RESTRICT,
 FOREIGN KEY(actor_id) REFERENCES users(user_id) ON DELETE RESTRICT
) ENGINE=InnoDB"""


async def migrate(conn, *, apply=False):
    info = (await conn.execute(text("SELECT TABLE_NAME,COLUMN_NAME,COLUMN_TYPE,IS_NULLABLE,COLUMN_DEFAULT "
        "FROM information_schema.columns WHERE TABLE_SCHEMA=DATABASE()"))).all()
    tables = {}
    for table, column, kind, nullable, default in info:
        tables.setdefault(table, {})[column] = (kind.lower(), nullable, default)
    required = {'orders': {'order_id','user_id','status','total','created_at','status_updated_at','checkout_key','checkout_fingerprint',
                          'stock_deducted','stock_returned_at'},
                'order_items': {'order_item_id','order_id','product_id','seller_id','product_name','price','quantity','shipped_at'},
                'products': {'product_id'}, 'users': {'user_id'}, 'schema_migrations': {'version'}}
    if any(not columns <= set(tables.get(table, {})) for table, columns in required.items()):
        raise ValueError('CHECKOUT_SCHEMA_PREREQUISITE_MISSING')
    engines = dict((await conn.execute(text('SELECT TABLE_NAME,ENGINE FROM information_schema.tables '
        'WHERE TABLE_SCHEMA=DATABASE()'))).all())
    if any(engines.get(table) != 'InnoDB' for table in required):
        raise ValueError('CHECKOUT_REQUIRES_INNODB')
    for table, column, kind in (('orders','order_id','int'),('orders','user_id','int'),
        ('order_items','order_item_id','int'),('products','product_id','int'),('users','user_id','int'),
        ('orders','checkout_key','varchar(36)'),('orders','checkout_fingerprint','varchar(64)')):
        if tables[table][column][0] != kind:
            raise ValueError('UNEXPECTED_CHECKOUT_PREREQUISITE_TYPE')
    for name, ddl in COLUMNS.items():
        if name in tables['orders']:
            expected_type = ddl.split()[0].lower().replace('boolean','tinyint(1)')
            expected_null = 'NO' if name == 'recipient_hold' else 'YES'
            kind, nullable, default = tables['orders'][name]
            if (kind != expected_type or nullable != expected_null or
                (str(default) != '0' if name == 'recipient_hold' else default is not None)):
                raise ValueError('UNEXPECTED_CHECKOUT_COLUMN')
    indexes = (await conn.execute(text("SELECT TABLE_NAME,INDEX_NAME,COLUMN_NAME,NON_UNIQUE,SUB_PART "
        "FROM information_schema.statistics WHERE TABLE_SCHEMA=DATABASE() ORDER BY SEQ_IN_INDEX"))).all()
    index_map = {}
    prefixes = set()
    for table, name, column, nonunique, sub_part in indexes:
        entry = index_map.setdefault((table,name), [[], nonunique])
        entry[0].append(column)
        if sub_part is not None:
            prefixes.add((table,name))
    for name, (kind, columns) in INDEXES.items():
        existing = index_map.get(('orders',name))
        if existing and (existing[0] != columns or existing[1] != (0 if kind=='UNIQUE' else 1)
                         or ('orders',name) in prefixes):
            raise ValueError('UNEXPECTED_CHECKOUT_INDEX')
    duplicate = (await conn.execute(text("SELECT 1 FROM orders WHERE user_id IS NOT NULL AND checkout_key IS NOT NULL "
        "GROUP BY user_id,checkout_key HAVING COUNT(*)>1 LIMIT 1"))).first()
    if duplicate:
        raise ValueError('DUPLICATE_CHECKOUT_KEYS_REQUIRE_REVIEW')
    fk_rows = (await conn.execute(text("SELECT k.TABLE_NAME,k.COLUMN_NAME,k.REFERENCED_TABLE_NAME,"
        "k.REFERENCED_COLUMN_NAME,r.DELETE_RULE FROM information_schema.key_column_usage k "
        "JOIN information_schema.referential_constraints r ON k.CONSTRAINT_SCHEMA=r.CONSTRAINT_SCHEMA "
        "AND k.TABLE_NAME=r.TABLE_NAME AND k.CONSTRAINT_NAME=r.CONSTRAINT_NAME "
        "WHERE k.CONSTRAINT_SCHEMA=DATABASE()"))).all()
    seller_fks = [tuple(row[2:]) for row in fk_rows if row[0]=='orders' and row[1]=='seller_id']
    if seller_fks and seller_fks != [('users','user_id','RESTRICT')]:
        raise ValueError('UNEXPECTED_ORDER_SELLER_FK')
    if 'seller_id' in tables['orders']:
        if (await conn.execute(text("SELECT 1 FROM orders o LEFT JOIN users u ON o.seller_id=u.user_id "
            "WHERE o.seller_id IS NOT NULL AND u.user_id IS NULL LIMIT 1"))).first():
            raise ValueError('ORPHAN_ORDER_SELLER_REQUIRE_REVIEW')
    if 'stock_movements' in tables:
        expected = {'movement_id':'bigint','order_id':'int','order_item_id':'int','product_id':'int',
            'kind':'varchar(10)','quantity':'int','actor_id':'int','evidence_ref':'varchar(100)','created_at':'datetime(6)'}
        if set(tables['stock_movements']) != set(expected) or any(
            tables['stock_movements'][name] != (kind,'YES' if name=='evidence_ref' else 'NO',None)
            for name,kind in expected.items()):
            raise ValueError('UNEXPECTED_STOCK_SCHEMA')
        extra = (await conn.execute(text("SELECT EXTRA FROM information_schema.columns WHERE TABLE_SCHEMA=DATABASE() "
            "AND TABLE_NAME='stock_movements' AND COLUMN_NAME='movement_id'"))).scalar_one()
        if (engines.get('stock_movements') != 'InnoDB' or extra.lower() != 'auto_increment'
                or index_map.get(('stock_movements','PRIMARY')) != [['movement_id'],0]):
            raise ValueError('UNEXPECTED_STOCK_PRIMARY_KEY')
        if index_map.get(('stock_movements','uq_stock_item_kind')) != [['order_item_id','kind'],0]:
            raise ValueError('UNEXPECTED_STOCK_UNIQUE')
        if index_map.get(('stock_movements','ix_stock_order_movement')) != [['order_id','movement_id'],1]:
            raise ValueError('UNEXPECTED_STOCK_INDEX')
        if any(table=='stock_movements' for table,name in prefixes):
            raise ValueError('UNEXPECTED_STOCK_INDEX')
        expected_fks = {('order_id','orders','order_id','RESTRICT'),('order_item_id','order_items','order_item_id','RESTRICT'),
                        ('product_id','products','product_id','RESTRICT'),('actor_id','users','user_id','RESTRICT')}
        if {tuple(row[1:]) for row in fk_rows if row[0]=='stock_movements'} != expected_fks:
            raise ValueError('UNEXPECTED_STOCK_FK')
        checks = (await conn.execute(text("SELECT tc.CONSTRAINT_NAME,cc.CHECK_CLAUSE,tc.ENFORCED "
            "FROM information_schema.table_constraints tc JOIN information_schema.check_constraints cc "
            "ON tc.CONSTRAINT_SCHEMA=cc.CONSTRAINT_SCHEMA AND tc.CONSTRAINT_NAME=cc.CONSTRAINT_NAME "
            "WHERE tc.TABLE_SCHEMA=DATABASE() AND tc.TABLE_NAME='stock_movements' AND tc.CONSTRAINT_TYPE='CHECK'"))).all()
        normalized = {name:re.sub(r'_utf8mb4|[`()\s]', '', clause.lower().replace("\\'", "'"))
                      for name,clause,enforced in checks if enforced=='YES'}
        if normalized.get('ck_stock_kind') != "kindin'deduct','return'" or normalized.get('ck_stock_quantity') != 'quantity>0':
            raise ValueError('UNEXPECTED_STOCK_CHECKS')
    report = {'version':VERSION,'missing_columns':[c for c in COLUMNS if c not in tables['orders']],
              'create_stock_movements':'stock_movements' not in tables,'applied':False}
    if not apply:
        return report
    for name in report['missing_columns']:
        await conn.execute(text(f'ALTER TABLE orders ADD COLUMN `{name}` {COLUMNS[name]}'))
    for name, (kind, columns) in INDEXES.items():
        if ('orders',name) not in index_map:
            await conn.execute(text(f"ALTER TABLE orders ADD {'UNIQUE INDEX' if kind=='UNIQUE' else 'INDEX'} "
                                    f"`{name}` ({','.join(columns)})"))
    if not seller_fks:
        await conn.execute(text('ALTER TABLE orders ADD CONSTRAINT fk_orders_seller FOREIGN KEY(seller_id) REFERENCES users(user_id) ON DELETE RESTRICT'))
    if report['create_stock_movements']:
        await conn.execute(text(STOCK_DDL))
    await conn.execute(text('INSERT IGNORE INTO schema_migrations(version) VALUES (:version)'),{'version':VERSION})
    report['applied'] = True
    return report


async def main():
    parser = argparse.ArgumentParser()
    for flag in ('apply','maintenance-confirmed','backup-confirmed'):
        parser.add_argument('--'+flag,action='store_true')
    args = parser.parse_args()
    if args.apply and not (args.maintenance_confirmed and args.backup_confirmed):
        parser.error('Apply requires maintenance and verified backup confirmation')
    engine = create_async_engine(os.environ['COFFEEHUB_MIGRATION_URL'],hide_parameters=True)
    try:
        async with engine.begin() as conn:
            print(json.dumps(await migrate(conn,apply=args.apply)))
    finally:
        await engine.dispose()


if __name__ == '__main__':
    asyncio.run(main())
