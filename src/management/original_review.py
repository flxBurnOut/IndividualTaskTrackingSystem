"""Reconcile physical originals with their existing archive paths."""
import hashlib
import os
from pathlib import Path, PurePosixPath

from . import library
from .resources import _digest, _plain_path, _native_path, _archive_path
from .schemas import BusinessError
from .sources import _owner


def scan(core,c, *, force=False):
    root=_plain_path(_native_path(core.root/library.ROOT_NAME))
    known={r[0].casefold():r for r in c.execute("""SELECT f.relative_path,f.sha256,
        coalesce(json_extract(e.data,'$.source_owner_id'),e.parent_id),e.id,f.size,f.mtime_ns,e.version FROM library_files f
        JOIN entities e ON e.id=f.entity_id""")}
    seen=set()
    items=[]
    issues=[]
    def fail(error):
        raise error
    if root.exists():
        for parent,dirs,files in root.walk(on_error=fail):
            for name in dirs:_plain_path(parent/name)
            for name in files:
                file=_plain_path(parent/name,file=True)
                path=library.relative(file.relative_to(root).as_posix())
                seen.add(path.casefold())
                if path.casefold() in known:
                    row = known[path.casefold()]
                    stamp = file.stat()
                    if force or (stamp.st_size,stamp.st_mtime_ns) != (row[4],row[5]):
                        digest,size = _digest(file)
                        if (digest,size) != (row[1],row[4]):
                            issues.append({'id':row[3],'version':row[6],'path':path,'state':'modified','observed_sha256':digest})
                    continue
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
    missing = [known[k] for k in sorted(set(known)-seen)]
    issues.extend({'id':r[3],'version':r[6],'path':r[0],'state':'missing'} for r in missing)
    return {'items':sorted(items,key=lambda r:r['path']), 'registered_count':len(known),
            'missing':[r[0] for r in missing], 'issues':issues}


def state(core,c,p):
    from .original_storage import entity_row, file_state
    row = entity_row(c,p['id'])
    if not row:
        raise BusinessError('not_file','该记录没有已登记原件。')
    status,path = file_state(core.root,row,force=p.get('force') is True)
    result = {'id':p['id'],'version':core.store.get(c,p['id'])['version'],'path':row['relative_path'],
              'state':status,'sha256':row['sha256'],'size':row['size']}
    if status=='modified':
        result['observed_sha256']=_digest(path)[0]
    return result


def prepare_resolution(core,p):
    from . import backup_v3
    from .resources import _read_json
    action = p.get('action')
    if action not in ('register_version','relink','restore'):
        raise BusinessError('validation','请选择登记当前版本、重新指定文件或从备份恢复。')
    with core.store.connect() as c:
        core._versioned(c,p)
        info=state(core,c,dict(p,force=True))
    path=_archive_path(core.root/library.ROOT_NAME/info['path'])
    if info['state']=='ok':
        return {**info,'action':'verified'}
    if info['state']=='modified' and p.get('observed_sha256') != info['observed_sha256']:
        raise BusinessError('entity_conflict','外部文件已经变化，请刷新后确认所见版本。')
    if action=='register_version':
        if info['state']!='modified':
            raise BusinessError('original_missing','请先重新指定缺失文件。')
        return {**info,'action':action,'size':path.stat().st_size}
    if action=='relink' and info['state']!='missing':
        raise BusinessError('validation','只有缺失原件可以重新指定文件。')
    token=hashlib.sha256(p['_operation_id'].encode()).hexdigest()
    stage=_archive_path(core.root/'.staging'/('repair-'+token))
    saved=None
    try:
        if action=='restore':
            snapshot = _plain_path(p['snapshot'])
            with backup_v3.vault(backup_v3.repository(snapshot)) as base:
                manifest=_read_json(snapshot/'manifest.json')
                if not any(f['path'].casefold()==info['path'].casefold() and f['sha256']==info['sha256'] for f in manifest['originals']):
                    raise BusinessError('backup_mismatch','所选快照没有该路径和内容版本。')
                core.resources._copy_verified(base/'objects'/info['sha256'],stage,info['sha256'],info['size'])
        else:
            core.resources._copy_verified(_archive_path(p['path'],file=True),stage,info['sha256'],info['size'])
        path.parent.mkdir(parents=True,exist_ok=True)
        if info['state']=='modified':
            if _digest(path)[0]!=info['observed_sha256']:
                raise BusinessError('entity_conflict','文件在恢复前变化，请重新核对。')
            # Keep the user's edit in the ordinary originals inventory so later
            # backups preserve it and reconciliation can offer registration.
            saved=_archive_path(path.with_name(library.safe_name(path.stem[:70]+' (外部编辑 '+token[:12]+')'+path.suffix)))
            if saved.exists():
                raise BusinessError('operation_pending','原文件目录中已保留一份外部编辑，请核对此前操作。')
            core.resources._copy_verified(path,saved,info['observed_sha256'],path.stat().st_size)
            old_mode=path.stat().st_mode
            try:
                path.chmod(0o600)
                os.replace(stage,path)
            except OSError:
                if path.exists():path.chmod(old_mode)
                raise
        else:
            from .resources import _publish_new
            _publish_new(stage,path)
        path.chmod(0o444)
    except PermissionError as error:
        raise BusinessError('file_in_use','文件正被其他程序打开，请关闭后再试。') from error
    finally:
        stage.unlink(missing_ok=True)
    return {**info,'action':action,'saved_external_edit':str(saved) if saved else None}


def apply_resolution(core,c,p,rid,prepared):
    old=core._versioned(c,p)
    path=_archive_path(core.root/library.ROOT_NAME/prepared['path'],file=True)
    expected=prepared['observed_sha256'] if prepared['action']=='register_version' else prepared['sha256']
    if _digest(path)!=(expected,prepared['size']):
        raise BusinessError('original_changed','文件在确认期间发生变化，请刷新状态。')
    path.chmod(0o444)
    rows=c.execute('SELECT entity_id FROM library_files WHERE relative_path=? COLLATE NOCASE',(prepared['path'],)).fetchall()
    for row in rows:
        entity=core.store.get(c,row[0])
        if prepared['action']=='register_version':
            from .materials import register as register_material
            name=entity['data'].get('original_name') or path.name
            key=register_material(c,expected,name)
            data={**entity['data'],'sha256':expected,'size':prepared['size'],'path':library.ROOT_NAME+'/'+prepared['path'],
                  'entries':[{'path':name,'sha256':expected,'size':prepared['size']}],
                  'extraction':{'material_key':key,'status':'pending','coverage':{'complete':False}}}
            entity=core._save(c,entity,{**entity,'data':data},rid,'original_new_version')
        library.register(c,entity,{'relative_path':prepared['path'],'size':prepared['size'],'mtime_ns':path.stat().st_mtime_ns})
    return {'id':old['id'],'state':'ok','sha256':expected,'saved_external_edit':prepared.get('saved_external_edit')}


def prepare(core,p):
    rel=library.relative(p['path'])
    path=_archive_path(core.root/library.ROOT_NAME/rel,file=True)
    if not p.get('sha256'):raise BusinessError('validation','请先核对原文件的内容。')
    data=core.resources.import_file(path,expected_sha256=p['sha256'],original=True)
    return {**data,'path':library.ROOT_NAME+'/'+rel,'library_relative_path':rel,'original_name':path.name,'source_owner_id':p.get('owner_id'),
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
    file.chmod(0o444)
    entity=core._create(c,{'type':'asset','title':data['original_name'],'data':{k:v for k,v in data.items() if not k.startswith('_')}},rid)
    library.register(c,entity,{'relative_path':path,'size':data['size'],'mtime_ns':file.stat().st_mtime_ns})
    if owner:core._dispatch(c,'link',{'source_id':owner['id'],'target_id':entity['id'],'kind':'uses'},rid)
    return {'id':entity['id'],'path':path,'same_content_count':len(matches),'reused':False}
