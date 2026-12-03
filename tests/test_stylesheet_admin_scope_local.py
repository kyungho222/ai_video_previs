"""Execute the real catalog predicate against a local SQL fixture."""
import sqlite3
import pytest
from ai_video.video_higgsfield_jutsu.python_backend.stylesheet_assets import StylesheetCatalog, StylesheetError


@pytest.fixture
def catalog():
    db=sqlite3.connect(':memory:');db.row_factory=sqlite3.Row
    db.execute("ATTACH DATABASE ':memory:' AS chatty")
    db.execute('CREATE TABLE chatty.stylesheet (id INTEGER, host TEXT, category_name TEXT, intro TEXT, type TEXT, image_path TEXT, updated_at TEXT, order_num INTEGER, is_use TEXT, is_deleted TEXT, user_id TEXT)')
    rows=[(1,'php8.han.kr','T','F','0'),(2,'admin.chatty.kr','T','F','42'),
          (3,'admin.chatty.kr','F','F','42'),(4,'admin.chatty.kr','T','T','42'),
          (5,'test.han.kr','T','F','42'),(6,'jun.han.kr','T','F','0')]
    for ident,host,active,deleted,user in rows:
        db.execute('INSERT INTO chatty.stylesheet VALUES (?,?,?,?,?,?,?,?,?,?,?)',
            (ident,host,'Asset '+str(ident),'Description','인물','image.png',None,ident,active,deleted,user))
    db.commit()
    class Cursor:
        def __enter__(self):self.value=None;return self
        def __exit__(self,*args):pass
        def execute(self,sql,params=()):
            if sql=='START TRANSACTION READ ONLY':return
            self.value=db.execute(sql.replace('%s','?'),params)
        def fetchall(self):return [dict(r) for r in self.value.fetchall()]
    class Connection:
        def cursor(self):return Cursor()
        def rollback(self):db.rollback()
        def close(self):pass
    config={'MARIA_DB_HOST':'fixture','MARIA_DB_PORT':'3306','MARIA_DB_USER':'test','MARIA_DB_PASSWORD':'test'}
    try:yield StylesheetCatalog(config,None,connect=lambda **kwargs:Connection())
    finally:db.close()


def test_admin_host_is_added_to_existing_active_shared_assets(catalog):
    assert [r['id'] for r in catalog.list()['items']]==[1,2,6]


def test_admin_selection_uses_same_scope_as_catalog(catalog):
    row=catalog._selected_row(2,'character')
    assert row['host']=='admin.chatty.kr'


@pytest.mark.parametrize('ident',[3,4,5])
def test_inactive_deleted_or_unshared_member_assets_remain_unavailable(catalog,ident):
    with pytest.raises(StylesheetError) as caught:catalog._selected_row(ident)
    assert caught.value.status==404
