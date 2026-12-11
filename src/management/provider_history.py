"""Cursor, identity and size checks shared by persisted provider turn readers."""
import uuid


class HistoryIncomplete(ValueError):
    pass


def canonical_uuid(value):
    if not isinstance(value,str) or len(value)!=36:
        return False
    try:
        return str(uuid.UUID(value)) == value
    except ValueError:
        return False


def page(reader, thread, cursor=None, *, limit=50, view='notLoaded'):
    params = {'threadId':thread,'limit':limit,'sortDirection':'desc','itemsView':view}
    if cursor is not None:
        params['cursor'] = cursor
    result = reader.request('thread/turns/list',params)
    if not isinstance(result,dict) or not isinstance(result.get('data'),list) or len(result['data'])>500:
        raise HistoryIncomplete('Invalid turn page')
    following=result.get('nextCursor')
    if following is not None and (not isinstance(following,str) or not following or following == cursor or len(following)>8192):
        raise HistoryIncomplete('Invalid history cursor')
    if any(not isinstance(row, dict) or not isinstance(row.get('id'), str) or not row['id'] for row in result['data']):
        raise HistoryIncomplete('Invalid turn row')
    return result['data'],following


def turn_pages(reader, thread, *, max_pages=40, limit=50, view='notLoaded', check=None, strict_ids=False):
    cursor = None
    cursors, identities = set(), set()
    for _ in range(max_pages):
        if check:
            check()
        rows,following=page(reader,thread,cursor,limit=limit,view=view)
        for row in rows:
            ident=row.get('id') if isinstance(row,dict) else None
            if not isinstance(ident,str) or not ident or ident in identities or strict_ids and not canonical_uuid(ident):
                raise HistoryIncomplete('Invalid or repeated turn identity')
            identities.add(ident)
        yield rows
        if following is None:
            return
        if following in cursors:
            raise HistoryIncomplete('Repeated history cursor')
        cursors.add(following)
        cursor=following
    raise HistoryIncomplete('History page limit reached')


def exact_turn(reader, thread, turn_id, **options):
    for rows in turn_pages(reader,thread,**options):
        for row in rows:
            if row['id']==turn_id:
                return row
    return None
