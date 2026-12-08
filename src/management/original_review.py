"""Reconcile physical originals with their existing archive paths."""
from pathlib import Path, PurePosixPath

from . import library
from .resources import _digest, _plain_path, _native_path, _archive_path
from .schemas import BusinessError
from .sources import _owner


def scan(core,c):
    root=_plain_path(_native_path(core.root/library.ROOT_NAME))
    known={r[0].casefold():r for r in c.execute("""SELECT f.relative_path,f.sha256,
        coalesce(json_extract(e.data,'$.source_owner_id'),e.parent_id),e.id FROM library_files f
        JOIN entities e ON e.id=f.entity_id""")}
    seen=set()
    items=[]
    def fail(error):
        raise error
    if root.exists():
        for parent,dirs,files in root.walk(on_error=fail):
            for name in dirs:_plain_path(parent/name)
            for name in files:
                file=_plain_path(parent/name,file=True)
                path=library.relative(file.relative_to(root).as_posix())
                seen.add(path.casefold())
                if path.casefold() in known:continue
                digest,size=_digest(file)
                nearest=set()
                for folder in PurePosixPath(path).parents:
                    if folder==PurePosixPath('.'):break
                    prefix=folder.as_posix().casefold()+'/'
                    nearest={r[2] for k,r in known.items() if k.startswith(prefix) and r[2]}
                    if nearest:break
                owner=next(iter(nearest)) if len(nearest)==1 else None
                items.append({'path':path,'sha256':digest,'size':size,'duplicate_count':sum(r[1]==digest for r in known.values()),
                              'owner_id':owner,'owner_title':core.store.get(c,owner)['title'] if owner else None})
    return {'items':sorted(items,key=lambda r:r['path']), 'registered_count':len(known),
            'missing':[known[k][0] for k in sorted(set(known)-seen)]}


def prepare(core,p):
    rel=library.relative(p['path'])
    path=_archive_path(core.root/library.ROOT_NAME/rel,file=True)
    if not p.get('sha256'):raise BusinessError('validation','请先核对原文件的内容。')
    data=core.resources.import_file(path,expected_sha256=p['sha256'])
    return {**data,'library_relative_path':rel,'original_name':path.name,'source_owner_id':p.get('owner_id'),
            'source_mtime_ns':path.stat().st_mtime_ns}


def register(core,c,p,rid,data):
    path=data['library_relative_path']
    owner=_owner(core,c,p.get('owner_id'))
    old=c.execute('SELECT entity_id,sha256 FROM library_files WHERE relative_path=? COLLATE NOCASE',(path,)).fetchone()
    if old:
        if old['sha256']!=data['sha256']:raise BusinessError('original_changed','已有登记的内容与原件不同。')
        return {'id':old['entity_id'],'reused':True}
    file=_archive_path(core.root/library.ROOT_NAME/path,file=True)
    if _digest(file)!=(data['sha256'],data['size']):raise BusinessError('original_changed','原件在核对期间发生变化。')
    matches=[r[0] for r in c.execute('SELECT entity_id FROM library_files WHERE sha256=? ORDER BY entity_id',(data['sha256'],))]
    entity=core._create(c,{'type':'asset','title':data['original_name'],'data':data},rid)
    library.register(c,entity,{'relative_path':path,'size':data['size'],'mtime_ns':file.stat().st_mtime_ns})
    if owner:core._dispatch(c,'link',{'source_id':owner['id'],'target_id':entity['id'],'kind':'uses'},rid)
    return {'id':entity['id'],'path':path,'same_content_count':len(matches),'reused':False}
