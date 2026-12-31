"""User-selected local file cleanup. Business links live independently of the bytes."""
import hashlib
import json
import sqlite3
from pathlib import Path
import shutil
import uuid

from . import backup_originals, library, original_storage
from .resources import ResourceError, SHA_PATTERN, _archive_path, _digest, _plain_path, _publish_new, _read_json
from .schemas import BusinessError
from .storage import encode

READABLE = {'.pdf','.docx','.pptx','.xlsx','.eml','.txt','.md','.csv','.tsv','.log','.json','.html','.htm',
            '.png','.jpg','.jpeg','.webp','.bmp','.gif','.tif','.tiff'}
MODES = {'trash','restore','purge','clear','reference'}
BACKUP_ERRORS = (BusinessError, ResourceError, OSError, sqlite3.Error, ValueError, KeyError,
                 TypeError, AttributeError, OverflowError, RecursionError)


def initialize(c):
    c.execute("""CREATE TABLE IF NOT EXISTS storage_trash(
        entity_id TEXT PRIMARY KEY,relative_path TEXT NOT NULL,sha256 TEXT NOT NULL,size INTEGER NOT NULL)""")


def page(core,c,p):
    offset,limit = p.get('offset',0),p.get('limit',40)
    if type(offset) is not int or offset<0 or type(limit) is not int or not 1<=limit<=100:
        raise BusinessError('validation','每页可查看 1 至 100 个文件。')
    source='storage_trash' if p.get('trash') else 'library_files'
    query=f"""WITH RECURSIVE files AS (SELECT * FROM {source}), owners(file,id) AS (
        SELECT e.id,coalesce(json_extract(e.data,'$.source_owner_id'),e.parent_id) FROM entities e JOIN files f ON f.entity_id=e.id
        UNION SELECT f.entity_id,l.source_id FROM files f JOIN links l ON l.target_id=f.entity_id
        UNION SELECT f.entity_id,l.target_id FROM files f JOIN links l ON l.source_id=f.entity_id
        UNION SELECT o.file,e.parent_id FROM owners o JOIN entities e ON e.id=o.id WHERE e.parent_id IS NOT NULL
        ), courses AS (SELECT o.file,e.id,e.title,a.term_id,h.course_id IS NOT NULL AS closed FROM owners o
        JOIN entities e ON e.id=o.id AND e.type='course' LEFT JOIN academic_members a ON a.entity_id=e.id
        LEFT JOIN academic_closures h ON h.course_id=e.id)
        SELECT f.*,e.title,e.version,(SELECT count(*) FROM files s WHERE s.sha256=f.sha256) AS copies,
        NOT EXISTS(SELECT 1 FROM owners o WHERE o.file=e.id AND o.id IS NOT NULL) AS orphan,
        (SELECT json_group_array(json_object('id',id,'title',title,'term',term_id,'closed',closed))
        FROM courses WHERE file=e.id) AS courses FROM files f JOIN entities e ON e.id=f.entity_id
        WHERE e.archived=? ORDER BY f.size DESC,f.relative_path,f.entity_id"""
    items=[]
    total=0
    ext=str(p.get('extension') or '').strip().lower().lstrip('.')
    for raw in c.execute(query,(int(bool(p.get('trash'))),)):
        row=dict(raw)
        suffix=Path(row['relative_path']).suffix.lower()
        courses=json.loads(row['courses'])
        if ext and suffix.lstrip('.')!=ext or p.get('duplicates') and row['copies']<2 or p.get('orphan') and not row['orphan']:
            continue
        readable=suffix in READABLE
        if isinstance(p.get('readable'),bool) and readable!=p['readable']:
            continue
        if any(p.get(k) is not None for k in ('course','term','closed')) and not any(
                (not p.get('course') or a['id']==p['course']) and (not p.get('term') or a['term']==p['term'])
                and (p.get('closed') is None or bool(a['closed'])==p['closed']) for a in courses):
            continue
        if offset<=total<offset+limit:
            items.append({**row,'courses':courses,'readable':readable})
        total+=1
    return {'items':items,'total':total,'next_offset':offset+limit if offset+limit<total else None}


def backup_status(core, p, details=None):
    """Only advisory. Never authorize removal from an old status or a failed probe."""
    try:
        path, manifest = selected_backup(core, p, details=details)
        return ('verified' if path else 'unconfigured'), path, manifest
    except BACKUP_ERRORS as exc:
        reason = {'BACKUP_BUSY':'busy', 'BACKUP_OFFLINE':'offline', 'BACKUP_MISSING':'invalid_path',
                  'SPACE_MISMATCH':'wrong_space'}.get(getattr(exc,'code',None),'failed')
        if getattr(exc, 'winerror', None) in {21, 53, 64, 67, 1167, 1231}:
            reason = 'offline'
        return reason, None, None


def overview(core,c):
    """Read metadata only. No file scan, cleanup authorization or caller-selected path."""
    from . import upgrade_storage
    errors = (BusinessError, ResourceError, OSError, sqlite3.Error, ValueError, KeyError, TypeError, AttributeError)
    result = {'upgrade': None, 'rehearsal': None}
    try:
        snapshots = upgrade_storage.completed_snapshots(core.root)
        result['upgrade'] = {'count': len(snapshots), 'last': snapshots[0][0] if snapshots else None,
                             'keep': upgrade_storage.retain_count(core.root)}
    except errors:
        pass
    receipt = c.execute("""SELECT created_at FROM all_receipts WHERE command='backup' AND epoch=?
                           ORDER BY revision DESC LIMIT 1""", (core.store.meta(c,'epoch'),)).fetchone()
    result['created_at'] = receipt[0] if receipt else None
    # Count identical bytes once within each category, not once per business link.
    groups = {}
    for key, table in [('originals', 'library_files'), ('trash', 'storage_trash')]:
        files = {(r[0],r[1]) for r in c.execute(f'SELECT DISTINCT sha256,size FROM {table}')}
        groups[key] = files
        result[key] = {'count': len(files), 'bytes': sum(size for _,size in files), 'covered': None}
    try:
        metadata = {}
        health, path, manifest = backup_status(core, {}, details=metadata)
        result['health'] = health
        if not path:
            result['state'] = 'missing' if health=='unconfigured' else 'unavailable'
            return result
        assets = {(a['sha256'],a['size']) for a in manifest['assets']}
        # Rehearsal and backup commands themselves also advance the revision.
        newer = c.execute("""SELECT created_at FROM all_receipts WHERE epoch=? AND revision>?
            AND command NOT IN ('backup','rehearse_backup') ORDER BY revision DESC LIMIT 1""",
            (core.store.meta(c,'epoch'), metadata['revision'])).fetchone()
        result['rehearsal'] = {**metadata, 'created_at':manifest['created_at'],
                               'newer_at': newer[0] if newer else None}
        for key, files in groups.items():
            result[key]['covered'] = len(files & assets)
        result['state'] = 'recorded'
    except errors:
        result['state'] = 'unavailable'
        result['health'] = 'failed'
    return result


def selected_backup(core,p, *, required=False, details=None):
    from . import storage_migration, backup_v3
    from contextlib import closing
    value = p.get('snapshot')
    pointer = _plain_path(core.root/'verified-backup.json')
    if not value and pointer.exists():
        value = _read_json(pointer)['snapshot']
        if not isinstance(value,str) or not Path(value).is_absolute():
            raise ResourceError('INVALID_MANIFEST','备份关联记录无效。')
    if not value:
        if required:
            raise BusinessError('backup_required','请先选择经过完整恢复演练的数据目录外备份。')
        return None,None
    candidate=Path(value)
    if candidate.anchor and not Path(candidate.anchor).is_dir():
        raise ResourceError('BACKUP_OFFLINE','请连接备份介质。')
    path=_plain_path(candidate)
    if not path.is_dir():
        raise ResourceError('BACKUP_MISSING','未找到已关联的快照目录。')
    base=backup_v3.repository(path)
    if base==core.root or core.root in base.parents:
        raise BusinessError('backup_required','请选择当前数据目录外的备份。')
    with backup_v3.vault(base):
        manifest, proof = storage_migration.proof_for(path, include_receipt=True)
        db=_plain_path(path/'database.sqlite3',file=True)
        if (manifest.get('format')!=backup_v3.FORMAT or manifest.get('state')!='complete'
                or manifest.get('id')!=path.name or db.stat().st_size!=manifest['database']['size']
                or type(proof.get('verified_at')) not in (int,float)):
            raise ResourceError('INVALID_MANIFEST','请重新核验备份清单及演练回执。')
        with closing(backup_v3.read_database(db,manifest)) as old, core.store.connect() as c:
            if core.store.meta(old,'epoch')!=core.store.meta(c,'epoch'):
                raise ResourceError('SPACE_MISMATCH','所选备份属于另一数据空间。')
            if details is not None:
                details.update(verified_at=proof['verified_at'], revision=core.store.meta(old,'revision'))
    return path,manifest


def file_info(core,c,p):
    entity=core.store.get(c,p['id'])
    f=original_storage.entity_row(c,entity['id'])
    if not f:
        row=c.execute('SELECT * FROM storage_trash WHERE entity_id=?',(entity['id'],)).fetchone()
        f=dict(row) if row else None
    if not f:
        raise BusinessError('not_file','请选择已登记的原件或回收站记录。')
    sha=f['sha256']
    others=c.execute("""SELECT count(*) FROM entities e WHERE id!=? AND type IN ('asset','bundle','artifact')
        AND coalesce(json_extract(data,'$.local_file_state'),'')!='cleared' AND (json_extract(data,'$.sha256')=?
        OR EXISTS(SELECT 1 FROM json_each(e.data,'$.entries') WHERE json_extract(value,'$.sha256')=?))""",(entity['id'],sha,sha)).fetchone()[0]
    same=c.execute('SELECT count(*) FROM library_files WHERE entity_id!=? AND relative_path=? COLLATE NOCASE',(entity['id'],f['relative_path'])).fetchone()[0]
    alternative=c.execute('SELECT * FROM library_files WHERE entity_id!=? AND sha256=? AND relative_path!=? COLLATE NOCASE',
                          (entity['id'],sha,f['relative_path'])).fetchall()
    alternate=any(original_storage.file_state(core.root,dict(r))[0]=='ok' for r in alternative)
    links=[dict(r) for r in c.execute("""SELECT DISTINCT e.id,e.type,e.title FROM entities e WHERE
        e.id IN (SELECT source_id FROM links WHERE target_id=? UNION SELECT target_id FROM links WHERE source_id=?
        UNION SELECT parent_id FROM entities WHERE id=? UNION SELECT json_extract(data,'$.source_owner_id') FROM entities WHERE id=?)
        ORDER BY e.type,e.title""",(entity['id'],)*4)]
    health,path,manifest=backup_status(core,p)
    backed=None
    if manifest:
        try:
            backed=any(a['sha256']==sha and a['size']==f['size'] for a in manifest['assets'])
        except BACKUP_ERRORS:
            health,path='failed',None
    actual=_archive_path(core.root/library.ROOT_NAME/library.relative(f['relative_path']))
    internal=_plain_path(core.root/'blobs'/sha)
    free=0
    if not same and (not others or alternate) and (actual.is_file() or entity['archived'] and internal.is_file()):
        free=f['size']
    token=hashlib.sha256(encode([entity['id'],entity['version'],f['relative_path'],sha,sorted(r['id'] for r in links),
                                 others,same,alternate,backed,str(path),f['size'],None if entity['archived'] else actual.is_file()]).encode()).hexdigest()
    return {**f,'version':entity['version'],'title':entity['title'],'archived':entity['archived'],'preview_token':token,
            'links':links,'other_records':others,'shared_path':bool(same),'alternate':alternate,'other_paths':len(alternative),
            'missing':not actual.is_file(),'backed_up':backed,'backup_health':health,
            'backup_snapshot':str(path) if path else None,'releasable_bytes':free}


def verify_removal(info, *, digest=False):
    """Bind a destructive action to the rehearsed snapshot and its actual object."""
    if info['mode'] not in ('clear','purge'):
        return
    if not info.get('backup_snapshot') or not info.get('backed_up'):
        raise BusinessError('backup_required','已停止清理。请先选择覆盖这份原件且通过恢复演练的完整备份。')
    from .backup_v3 import repository, vault
    from .storage_migration import proof_for
    snapshot=Path(info['backup_snapshot'])
    sha,size=info['sha256'],info['size']
    try:
        with vault(repository(snapshot)) as base:
            manifest=proof_for(snapshot)
            if not any((a['sha256'],a['size'])==(sha,size) for a in manifest['assets']):
                raise BusinessError('backup_required','所选快照未覆盖这份原件。')
            obj=_plain_path(base/'objects'/sha,file=True)
            stat=obj.stat()
            stamp=[stat.st_dev,stat.st_ino,stat.st_size,stat.st_mtime_ns,stat.st_ctime_ns]
            if digest:
                if _digest(obj)!=(sha,size):
                    raise BusinessError('backup_changed','备份内容校验失败，已停止清理。')
                info['backup_object_stamp']=stamp
            elif stamp!=info.get('backup_object_stamp'):
                raise BusinessError('backup_changed','备份对象已变化，请重新核验。')
    except (OSError, ResourceError) as error:
        raise BusinessError('backup_changed','无法核验备份对象，已停止清理。') from error


def prepare_file(core,p):
    mode=p.get('mode')
    if mode not in MODES or p.get('confirm') is not True or mode=='purge' and p.get('permanent') is not True:
        raise BusinessError('confirmation_required','请核对资料预览并确认所选操作。')
    with core.store.connect() as c:
        entity=core._versioned(c,p)
        info=file_info(core,c,p)
        if p.get('preview_token') is not None and p['preview_token']!=info['preview_token']:
            raise BusinessError('storage_changed','文件关联或备份状态已变化，请重新预览。')
        if entity['archived'] and mode not in ('restore','purge') or mode=='restore' and not entity['archived']:
            raise BusinessError('storage_state','文件状态已变化，请刷新列表。')
        if mode in ('purge','clear','reference') and info['other_paths'] and not info['shared_path']:
            other=c.execute('SELECT * FROM library_files WHERE sha256=? AND relative_path!=? COLLATE NOCASE',
                            (info['sha256'],info['relative_path']))
            if not any(original_storage.file_state(core.root,dict(r),force=True)[0]=='ok' for r in other):
                raise BusinessError('shared_original_changed','共用此内容的其他路径缺失或已被修改，请先核对其他引用。')
        if mode=='purge' and c.execute('SELECT 1 FROM entities WHERE parent_id=?',(entity['id'],)).fetchone():
            raise BusinessError('has_children','此资料仍有下属记录，请先调整归属。')
    sha,size=info['sha256'],info['size']
    info['mode']=mode
    if p.get('missing_only'):
        if mode!='purge' or not info['missing'] or info['archived'] or not p.get('preview_token'):
            raise BusinessError('storage_changed','仅可删除已预览的缺失原件记录，请重新对账。')
        info['missing_only']=True
    verify_removal(info,digest=True)
    dest=_archive_path(core.root/library.ROOT_NAME/library.relative(info['relative_path']))
    internal=_plain_path(core.root/'blobs'/sha)
    if mode=='restore':
        if dest.exists() and _digest(dest)!=(sha,size):
            raise BusinessError('edited_copy','原位置已有其他内容，请先核对。')
        if not dest.exists():
            source=core.resources._blob(sha)
            dest.parent.mkdir(parents=True,exist_ok=True)
            tmp=_plain_path(core.root/'.staging'/('restore-'+uuid.uuid4().hex))
            try:
                core.resources._copy_verified(source,tmp,sha,size)
                _publish_new(tmp,dest)
            finally:
                tmp.unlink(missing_ok=True)
        dest.chmod(0o444)
        return {**info,'mode':mode,'mtime_ns':dest.stat().st_mtime_ns}
    if mode=='reference':
        from .workspace import prepare_local_file
        ext=prepare_local_file({'path':p['path']})
        external=_archive_path(ext['local_path'],file=True)
        external_logical=Path(ext['local_path']).resolve()
        if core.root==external_logical or core.root in external_logical.parents or _digest(external)!=(sha,size):
            raise BusinessError('reference_mismatch','请选择软件目录外、内容一致的原文件。')
        info['reference']=ext
    if dest.exists() and not entity['archived'] and _digest(dest)!=(sha,size):
        raise BusinessError('edited_copy','原件已有外部修改，请先核对此版本。')
    preserve=mode=='trash' or info['other_records'] and not info['alternate'] and not info['shared_path']
    if preserve:
        if internal.exists():
            if _digest(internal)!=(sha,size):raise BusinessError('source_integrity','保留副本完整性异常。')
        else:
            source=dest if dest.is_file() else core.resources._blob(sha)
            tmp=_plain_path(core.root/'.staging'/('retain-'+uuid.uuid4().hex))
            try:
                core.resources._copy_verified(source,tmp,sha,size)
                _publish_new(tmp,internal)
                info['retained_bytes']=size
            finally:
                tmp.unlink(missing_ok=True)
    return {**info,'mode':mode}


def apply_file(core,c,p,rid,info):
    old=core._versioned(c,p)
    mode=info['mode']
    verify_removal(info)
    expected=p.get('preview_token') or (info['preview_token'] if mode in ('clear','purge') else None)
    if expected is not None and file_info(core,c,p)['preview_token']!=expected:
        raise BusinessError('storage_changed','文件关联或备份状态已变化，请重新预览。')
    if mode=='restore':
        entity=core._save(c,old,{**old,'archived':False},rid,'restore_local_file')
        library.register(c,entity,info)
        c.execute('DELETE FROM storage_trash WHERE entity_id=?',(old['id'],))
    else:
        c.execute('DELETE FROM library_files WHERE entity_id=?',(old['id'],))
        if mode=='trash':
            c.execute('INSERT INTO storage_trash VALUES (?,?,?,?)',(old['id'],info['relative_path'],info['sha256'],info['size']))
            core._save(c,old,{**old,'archived':True},rid,'recycle_local_file')
        elif mode=='purge':
            c.execute('DELETE FROM storage_trash WHERE entity_id=?',(old['id'],))
            c.execute('DELETE FROM academic_cleanup WHERE entity_id=?',(old['id'],))
            c.execute('DELETE FROM links WHERE source_id=? OR target_id=?',(old['id'],old['id']))
            c.execute('DELETE FROM entities WHERE id=?',(old['id'],))
            core.store.change(c,rid,'purge_local_file',old)
        else:
            data={k:v for k,v in old['data'].items() if k not in ('sha256','path','entries','extraction','library_relative_path')}
            data.update(cleared_sha256=info['sha256'],local_file_state='cleared',previous_relative_path=info['relative_path'])
            if mode=='reference':
                data.update(info['reference'])
            core._save(c,old,{**old,'type':'file_reference' if mode=='reference' else old['type'],'data':data},rid,'clear_local_file')
    return {'id':old['id'],'mode':mode,'relative_path':info['relative_path']}


def finish(core,rid):
    with core.store.lock,core.store.connect() as c:
        row=c.execute("SELECT result FROM io_operations WHERE request_id=? AND status='committed'",(rid,)).fetchone()
        if not row:return {'state':'pending'}
        info=json.loads(row[0])
        if info.get('cleanup',{}).get('state')=='complete':return info['cleanup']
        sha=info['sha256']
        file=_archive_path(core.root/library.ROOT_NAME/library.relative(info['relative_path']))
        other=c.execute('SELECT 1 FROM library_files WHERE relative_path=? COLLATE NOCASE',(info['relative_path'],)).fetchone()
        freed=0
        try:
            verify_removal(info)
            if info['mode']!='restore' and not info.get('missing_only') and not info['archived'] and not other and file.exists():
                library._remove_old(file,sha,info['size'])
                freed+=info['size']
            internal=_plain_path(core.root/'blobs'/sha)
            if internal.is_file() and info['mode']!='trash':
                canonical=original_storage.by_hash(core.root,sha,verify=True)
                entries={a['sha256'] for a in backup_originals.select_assets(c)}
                trash=c.execute('SELECT 1 FROM storage_trash WHERE sha256=?',(sha,)).fetchone()
                chunk=c.execute('SELECT 1 FROM material_chunks WHERE sha256=?',(sha,)).fetchone()
                cache=_plain_path(core.root/'cache'/'materials'/sha)
                if not trash and (not chunk or cache.is_file()) and (canonical or sha not in entries):
                    if _digest(internal)==(sha,info['size']):
                        internal.unlink()
                        freed+=info['size']
            cleanup={'state':'complete','removed_bytes':freed,'released_bytes':max(0,freed-info.get('retained_bytes',0))}
        except (BusinessError,ResourceError,OSError) as error:
            cleanup={'state':'pending','message':str(error)[:250],'removed_bytes':freed}
        info['cleanup']=cleanup
        c.execute('UPDATE io_operations SET result=? WHERE request_id=?',(encode(info),rid))
        return cleanup


def cache_inventory(core,c):
    chunks={a['sha256']:a['size'] for a in backup_originals.cache_assets(c)}
    folder=_plain_path(core.root/'cache'/'materials')
    if folder.is_dir():
        for file in folder.iterdir():
            if SHA_PATTERN.fullmatch(file.name):
                chunks[file.name]=_plain_path(file,file=True).stat().st_size
    derived={}
    for (raw,) in c.execute("SELECT data FROM entities WHERE type='asset'"):
        for entry in json.loads(raw).get('entries',[]):
            if entry.get('path','').startswith('derived/') and SHA_PATTERN.fullmatch(str(entry.get('sha256'))):
                derived[entry['sha256']]=entry['size']
    return {'chunks':chunks,'derived':derived}


def cache_summary(info):
    return {key:{'objects':len(members),'bytes':sum(members.values())} for key,members in info.items()}


def reset_cache(core,c,rid,info):
    from . import backup_v3, materials
    for row in c.execute("SELECT * FROM entities WHERE type='asset' AND data LIKE '%derived/%'").fetchall():
        entity=core.store.entity(row)
        data=dict(entity['data'])
        original=data.get('sha256')
        if not original:
            continue
        entries=[item for item in data.get('entries',[]) if not item.get('path','').startswith('derived/')]
        if len(entries)==len(data.get('entries',[])):
            continue
        key=materials.register(c,original,data.get('original_name') or entity['title'])
        data.update(entries=entries,extraction={'material_key':key,'status':'pending','coverage':{'complete':False}})
        c.execute('UPDATE entities SET data=? WHERE id=?',(encode(data),entity['id']))
    backup_v3.reset_material_cache(c)
    core.store.change(c,rid,'clear_material_cache')
    return cache_summary(info)


def finish_cache(core,rid):
    with core.store.lock,core.store.connect() as c:
        row=c.execute("SELECT result FROM io_operations WHERE request_id=? AND status='committed'",(rid,)).fetchone()
        if not row:return {'state':'pending'}
        info=json.loads(row[0])
        if info.get('cleanup',{}).get('state')=='complete':return info['cleanup']
        required={a['sha256'] for a in backup_originals.select_assets(c)}
        required.update(r[0] for r in c.execute('SELECT sha256 FROM library_files UNION SELECT sha256 FROM storage_trash'))
        active={a['sha256'] for a in backup_originals.cache_assets(c)}
        freed=0
        pending=0
        for sha,size in (info['chunks']|info['derived']).items():
            if not SHA_PATTERN.fullmatch(sha) or sha in active:continue
            candidates=[core.root/'cache'/'materials'/sha]
            if sha not in required:candidates.append(core.root/'blobs'/sha)
            for candidate in candidates:
                file=_plain_path(candidate)
                if not file.exists():continue
                if _digest(file)!=(sha,size):
                    pending+=1
                    continue
                try:
                    file.unlink()
                    freed+=size
                except PermissionError:
                    pending+=1
        result={'state':'pending' if pending else 'complete','removed_bytes':freed,'retained':pending}
        info['cleanup']=result
        c.execute('UPDATE io_operations SET result=? WHERE request_id=?',(encode(info),rid))
        return result


def residual_root(core,category):
    roots={'assistant':'Codex事务助手','exports':'exports','imports':'imports','backups':'backups'}
    if category not in roots:raise BusinessError('validation','未知的本地清理范围。')
    return _plain_path(core.root/roots[category])


def residual_tree(core,c,category,name):
    import hashlib
    base=residual_root(core,category)
    if (not isinstance(name,str) or Path(name).name!=name or name in ('','.','..')
            or name.startswith('.') or ':' in name or '/' in name or '\\' in name):
        raise BusinessError('protected_path','不能选择此路径。')
    path=_plain_path(base/name)
    if path.resolve().parent!=base.resolve():
        raise BusinessError('protected_path','路径已离开所选目录。')
    if category=='assistant' and name.casefold() in {'skills','agents','config','agents.md','agents.override.md','开始使用.md','readme.md','config.toml'}:
        raise BusinessError('protected_path','受管工作区配置保留。')
    if category=='backups' and not (path.is_dir() and (path/'manifest.json').is_file()
            and _read_json(path/'manifest.json').get('format') in {'management-backup/1','management-backup/2'}):
        raise BusinessError('protected_path','v3 备份请通过快照清理操作管理。')
    if not path.exists():raise BusinessError('not_found','此目录项已移走。')
    for (saved,) in c.execute("SELECT json_extract(data,'$.local_path') FROM entities WHERE type='file_reference'"):
        if saved and (Path(saved).absolute()==path or path in Path(saved).absolute().parents):
            raise BusinessError('file_referenced','此位置仍在业务记录中登记为外部引用。')
    digest=hashlib.sha256()
    total=count=0
    def add(member):
        nonlocal total,count
        member=_archive_path(member)
        s=member.stat()
        digest.update(encode([member.relative_to(path).as_posix(),s.st_size,s.st_mtime_ns,s.st_ino]).encode())
        if member.is_file():
            total+=s.st_size
            count+=1
    def fail(error):raise error
    if path.is_dir():
        for parent,dirs,files in path.walk(on_error=fail):
            dirs.sort(); files.sort()
            for n in dirs+files:add(parent/n)
    else:add(path)
    return {'category':category,'name':name,'path':str(path),'bytes':total,'files':count,'fingerprint':digest.hexdigest()}


def residuals(core,c):
    items=[]
    for category in ('assistant','exports','imports','backups'):
        base=residual_root(core,category)
        if not base.is_dir():continue
        for entry in sorted(base.iterdir()):
            try:items.append(residual_tree(core,c,category,entry.name))
            except (BusinessError,ResourceError,PermissionError):continue
    return {'items':items}


def clean_unregistered(core,p):
    """Only the exact loose file reviewed and covered by the selected backup."""
    rel=library.relative(p.get('path'))
    if p.get('permanent') is not True:
        raise BusinessError('confirmation_required','请确认永久清理未登记文件。')
    path=_archive_path(core.root/library.ROOT_NAME/rel,file=True)
    sha,size=_digest(path)
    if sha!=p.get('sha256') or size!=p.get('size'):
        raise BusinessError('storage_changed','文件已变化，请重新对账。')
    snapshot,manifest=selected_backup(core,p,required=True)
    covered=any(f['path']==rel and not f['registered'] and (f['sha256'],f['size'])==(sha,size)
                for f in manifest['originals'])
    info={'mode':'purge','entity_id':None,'backup_snapshot':str(snapshot),'backed_up':covered,'sha256':sha,'size':size}
    verify_removal(info,digest=True)
    with core.store.lock,core.store.connect() as c:
        if any(name.casefold()==rel.casefold() for (name,) in c.execute('SELECT relative_path FROM library_files')):
            raise BusinessError('storage_changed','文件已登记，请重新对账。')
        for (local,) in c.execute("SELECT json_extract(data,'$.local_path') FROM entities WHERE type='file_reference'"):
            if local and Path(local).exists() and path.samefile(local):
                raise BusinessError('file_referenced','该文件仍有外部路径引用。')
        original_storage.check_jobs(c,info)
        with original_storage.delete_access(path):
            verify_removal(info)
        library._remove_old(path,sha,size)
    return {'removed_bytes':size,'removed_files':1}


def clean_residual(core,p):
    if p.get('confirm') is not True:raise BusinessError('confirmation_required','请先核对扫描结果。')
    category=p.get('category')
    if category=='unregistered':return clean_unregistered(core,p)
    if category=='upgrade':
        from .upgrade_storage import retain_count,prune_snapshots
        return prune_snapshots(core.root,retain_count(core.root),apply=True)
    if category=='backups':
        selected_backup(core,p,required=True)
    with core.store.connect() as c:
        item=residual_tree(core,c,category,p.get('name'))
    if p.get('fingerprint')!=item['fingerprint']:
        raise BusinessError('storage_changed','目录内容已发生变化，请重新扫描。')
    path=_plain_path(item['path'])
    base=residual_root(core,category).resolve()
    if path.resolve().parent!=base:
        raise BusinessError('protected_path','清理目标已离开所选范围。')
    if path.is_dir():
        shutil.rmtree(path)
    else:
        path.unlink()
    return {'removed_bytes':item['bytes'],'removed_files':item['files']}
