import argparse
import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import uuid
import psutil
from workflow import runtime_directory, require_test_workspace, checked_path
from management.client import Client
from management import __version__
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]
EXE = runtime_directory(__version__) / 'PersonalManagementService.exe'
GUI = EXE.with_name('PersonalManagement.exe')


async def verify_frozen_mcp_plan_revision(client, params):
    """Exercise packaged MCP dispatch against this smoke run's isolated service.

    Business writes cross the frozen stdio entry through generic commands and
    the typed original-archive tool. The source Client only inspects the same
    synthetic service. No model request, Codex session or production data root
    is involved.
    """
    day, page_limit = '2038-05-01', 16 * 1024
    encoded_size = lambda value: len(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                               separators=(',', ':')).encode('utf-8'))
    raw = client.query('capabilities')
    raw_bytes = encoded_size(raw)
    assert raw_bytes > page_limit and 'revise_plan' in raw['commands'], 'Fixture must exercise the oversized registry'
    assert not client.query('settings')['settings']['ai']['enabled'], 'Smoke must not enable models'
    jobs_before = client.query('jobs')['total']
    plans_before = client.query('list', type='plan')['total']
    evidence = {'transport': 'frozen_stdio_mcp', 'date': day, 'raw_capabilities_bytes': raw_bytes}

    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()

            async def call(tool, args, error_code=None):
                response = await session.call_tool(tool, args)
                error_text = '\n'.join(block.text for block in response.content if hasattr(block, 'text'))
                if error_code is not None:
                    assert response.is_error, f'{tool} unexpectedly succeeded; expected {error_code}'
                    # The stdio server adds a human-readable tool-error prefix.
                    # Inspect its structured JSON detail without assuming that
                    # the transport text starts at the opening JSON brace.
                    start = error_text.find('{')
                    assert start >= 0, error_text
                    detail, _ = json.JSONDecoder().raw_decode(error_text[start:])
                    assert detail['code'] == error_code, error_text
                    return None
                assert not response.is_error, f'{tool}: {error_text}'
                assert isinstance(response.structured_content, dict), f'{tool} returned no structured result'
                return response.structured_content

            async def arguments(name, payload):
                state = await call('query_business', {'name': 'state'})
                return {'name': name, 'payload': payload, 'request_id': str(uuid.uuid4()),
                        'epoch': state['epoch'], 'expected_revision': state['revision']}

            async def execute(name, payload):
                return await call('execute_command', await arguments(name, payload))

            names, cursor, version, page_bytes = [], 0, None, []
            for _ in range(100):
                query = {'offset': cursor, 'limit': 20}
                if version is not None:
                    query['version'] = version
                page = await call('query_business', {'name': 'capabilities', 'params': query})
                page_bytes.append(encoded_size(page))
                assert page_bytes[-1] <= page_limit and 'context' not in page
                names.extend(page['commands'])
                cursor, version = page['next_offset'], page['version']
                if cursor is None:
                    break
            else:
                raise AssertionError('Capability index did not finish within the smoke page bound')
            assert names == sorted(raw['commands']) and 'revise_plan' in names
            evidence['public_capabilities_max_bytes'] = max(page_bytes)
            evidence['public_capabilities_complete'] = True

            predecessor = (await execute('create', {'type': 'task', 'title': 'Synthetic frozen prerequisite'}))['result']['entity']
            dependent = (await execute('create', {'type': 'task', 'title': 'Synthetic frozen dependent'}))['result']['entity']
            await execute('link', {'source_id': dependent['id'], 'target_id': predecessor['id'], 'kind': 'depends_on'})
            old = (await execute('create_plan', {'date': day, 'mode': 'no_precise_time',
                'title': 'Synthetic frozen original plan', 'blocks': [
                    {'target_id': predecessor['id'], 'minutes': 20},
                    {'target_id': dependent['id'], 'minutes': 20}]}))['result']['entity']
            original_blocks = old['data']['blocks']
            payload = {'date': day, 'plan_id': old['id'], 'plan_version': old['version'],
                       'mode': 'no_precise_time', 'blocks': original_blocks}

            for invalid_blocks in (list(reversed(original_blocks)), original_blocks[1:]):
                before_state = client.state()
                before_review = client.query('daily_review', date=day)
                args = await arguments('revise_plan', {**payload, 'blocks': invalid_blocks})
                await call('execute_command', args, error_code='dependency')
                assert client.state() == before_state
                assert client.query('daily_review', date=day) == before_review
                assert client.query('get', id=old['id'])['entity'] == old
                assert not (await call('recover_receipt', {'request_id': args['request_id']}))['found']
            evidence.update(dependency_reorder_rejected=True, prerequisite_removal_rejected=True,
                            rejected_revision_keeps_original=True)

            revised_title = 'Synthetic frozen revised dependency plan'
            valid_args = await arguments('revise_plan', {**payload, 'title': revised_title,
                'blocks': [{**original_blocks[0], 'minutes': 30}, original_blocks[1]]})
            receipt = await call('execute_command', valid_args)
            revised = receipt['result']['entity']
            assert revised['id'] != old['id'] and revised['title'] == revised_title
            assert revised['data']['supersedes_id'] == old['id']
            assert [block['target_id'] for block in revised['data']['blocks']] == [predecessor['id'], dependent['id']]
            assert revised['data']['blocks'][0]['minutes'] == 30
            assert client.query('daily_tasks', date=day)['plan']['id'] == revised['id']
            assert client.query('get', id=old['id'])['entity'] == old
            state_after = client.state()
            replay = await call('execute_command', valid_args)
            assert replay['replayed'] and replay['result'] == receipt['result']
            assert client.state() == state_after
            stale_args = await arguments('revise_plan', payload)
            await call('execute_command', stale_args, error_code='plan_conflict')
            assert client.state() == state_after
            assert not (await call('recover_receipt', {'request_id': stale_args['request_id']}))['found']
            assert client.query('list', type='plan')['total'] == plans_before + 2
            evidence.update(valid_revision_supersedes_original=True, old_plan_version_rejected=True,
                            identical_request_replayed_without_duplicate=True)

            context = await call('prepare_context', {'goal': 'Read synthetic frozen dependency direction',
                'scope': {'kind': 'daily_plan', 'date': day}})
            operation_id = context['operation_id']

            async def details(identifier):
                offset, item_version, fragments, reader = 0, None, [], None
                for _ in range(20):
                    args = {'operation_id': operation_id, 'id': identifier, 'offset': offset}
                    if item_version is not None:
                        args['version'] = item_version
                    page = await call('read_context_item', args)
                    assert encoded_size(page) <= page_limit
                    reader = page.get('dependencies', reader)
                    if 'item' in page:
                        assert page['complete'] and page['next_offset'] is None
                        return page['item'], reader
                    fragments.append(page['json_fragment'])
                    offset, item_version = page['next_offset'], page['version']
                    if offset is None:
                        assert page['complete']
                        return json.loads(''.join(fragments)), reader
                raise AssertionError('Dependency reader did not finish within the smoke page bound')

            body, reader = await details(dependent['id'])
            assert body['id'] == dependent['id'] and reader['reader'] == 'read_context_item'
            graph, _ = await details(reader['id'])
            assert graph['entity_id'] == dependent['id'] and graph['as_of_date'] == day
            assert [item['id'] for item in graph['predecessors']] == [predecessor['id']]
            assert not graph['predecessors'][0]['completed'] and not graph['dependents']
            _, reverse_reader = await details(predecessor['id'])
            reverse, _ = await details(reverse_reader['id'])
            assert not reverse['predecessors']
            assert [item['id'] for item in reverse['dependents']] == [dependent['id']]
            assert client.state() == state_after
            assert client.query('jobs')['total'] == jobs_before
            evidence.update(dependency_reader_both_directions=True, planning_is_not_completion=True,
                            business_revision_unchanged_by_reads=True, model_jobs_added=0)

            archive_owner = (await execute('create', {'type': 'course',
                'title': 'Synthetic frozen archive course'}))['result']['entity']
            archive_bytes = b'Synthetic packaged original for archive verification.'
            archive_input = checked_path(client.data_dir.parent / 'synthetic-frozen-archive.txt', ROOT / '.build' / 'checks')
            archive_input.write_bytes(archive_bytes)
            imported = (await execute('import_asset', {'owner_id': archive_owner['id'],
                'path': str(archive_input), 'library_subdir': ''}))['result']
            original = imported['entity']; old_path = Path(imported['library']['path'])
            destinations = await call('query_business', {'name': 'library_destinations',
                'params': {'id': original['id']}})
            assert destinations['owner_id'] == archive_owner['id']
            assert destinations['current']['id'] == original['id']
            assert destinations['current']['library_subdir'] == ''
            assert any(item['subdir'] == '' for item in destinations['items'])
            assert old_path == Path(destinations['path']) / archive_input.name
            assert old_path.read_bytes() == archive_bytes
            guarded = await arguments('refile_source', {'id': original['id'],
                'version': original['version'], 'library_subdir': 'Slides'})
            typed_args = {**guarded['payload'], **{key: guarded[key]
                for key in ('request_id', 'epoch', 'expected_revision')}}
            archived = await call('refile_source', typed_args)
            moved = archived['result']['entity']; new_path = Path(archived['result']['library']['path'])
            assert moved['id'] == original['id'] and moved['data']['sha256'] == original['data']['sha256']
            assert moved['version'] == original['version'] + 1
            assert new_path == old_path.parent / 'Slides' / old_path.name
            assert new_path.read_bytes() == archive_bytes and not old_path.exists()
            assert archived['archive_cleanup']['status'] == 'removed'
            archive_state = client.state()
            replayed = await call('refile_source', typed_args)
            assert replayed['replayed'] and replayed['result'] == archived['result']
            assert client.state() == archive_state
            current = await call('query_business', {'name': 'library_destinations', 'params': {'id': original['id']}})
            reopened = await call('query_business', {'name': 'open_resource', 'params': {'id': original['id']}})
            assert current['current']['version'] == moved['version']
            assert current['current']['library_subdir'] == 'Slides'
            assert current['current']['relative_path'] == moved['data']['library_relative_path']
            assert Path(current['current']['path']) == Path(reopened['path']) == new_path
            assert not old_path.exists() and client.state() == archive_state
            assert client.query('jobs')['total'] == jobs_before
            assert client.query('list', type='plan')['total'] == plans_before + 2
            evidence['original_archive'] = {'typed_tool': 'refile_source', 'same_asset_id_and_hash': True,
                'owner_relative_destination': 'Slides', 'previous_copy_removed': True,
                'identical_request_replayed_without_duplicate': True, 'current_location_read_back': True,
                'relative_path': moved['data']['library_relative_path'], 'passed': True}
            evidence['passed'] = True
    return evidence


async def verify_frozen_mcp_material_continuation(client, params):
    """Read synthetic originals through the packaged MCP, with no quota resets."""
    import base64
    import hashlib
    from reportlab.pdfgen import canvas
    from management.context_service import MAX_PAGE_BYTES, size

    root = checked_path(client.data_dir.parent, ROOT / '.build' / 'checks')
    text = ('Synthetic complete reading 中文 "quoted" evidence.\n' * 3800) + 'FINAL_TEXT_MARKER'
    text_path = root / 'synthetic-long-context.txt'
    text_path.write_bytes(text.encode('utf-8'))
    pdf_path = root / 'synthetic-four-page-context.pdf'
    document = canvas.Canvas(str(pdf_path), pagesize=(600, 800))
    for number in range(1, 5):
        document.drawString(35, 770, f'SYNTHETIC PAGE {number}')
        for row in range(29):
            document.drawString(35, 740-row*20,
                f'Row {row:02d}: Synthetic reading evidence with dates, criteria and required details.')
        document.rect(30, 150, 530, 600)
        if number == 4:
            document.drawString(35, 100, 'FINAL_PAGE_RUBRIC: synthetic score 40 percent')
        document.showPage()
    document.save()
    sources = [client.command('add_source', {'kind':'file', 'path':str(path)})['result']['entity']
               for path in (text_path, pdf_path)]
    before, jobs_before = client.state(), client.query('jobs')['total']
    evidence = {'transport':'frozen_stdio_mcp', 'synthetic_only':True}

    async def call(session, tool, args):
        response = await session.call_tool(tool, args)
        blocks = [block.text for block in response.content if block.type == 'text']
        assert not response.is_error, f'{tool}: ' + '\n'.join(blocks)
        value = response.structured_content or json.loads(blocks[0])
        maximum = 64*1024 if tool in {'read_material_batch', 'read_context_batch'} else MAX_PAGE_BYTES
        assert size(value) <= maximum or tool == 'prepare_context'
        images = [block for block in response.content if block.type == 'image']
        if tool == 'read_material_batch':
            expected = [item['content'] for item in value['items'] if item['content']['kind'] == 'image']
            assert len(images) == len(expected)
            for picture, metadata in zip(images, expected):
                raw = base64.b64decode(picture.data)
                assert picture.mime_type == 'image/png' and raw.startswith(b'\x89PNG\r\n\x1a\n')
                assert hashlib.sha256(raw).hexdigest() == metadata['sha256']
        elif value.get('content', {}).get('kind') == 'image':
            assert len(images) == 1 and images[0].mime_type == 'image/png'
            raw = base64.b64decode(images[0].data)
            assert raw.startswith(b'\x89PNG\r\n\x1a\n')
            assert hashlib.sha256(raw).hexdigest() == value['content']['sha256']
        else:
            assert not images
        return value

    for source, is_pdf in zip(sources, (False, True)):
        operation, keys, pieces, pictures = None, [], [], []
        # Closing and recreating the frozen MCP process must preserve the exact
        # source position; all progress lives in this isolated business service.
        for connection in range(2):
            async with stdio_client(params) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    opened = await call(session, 'prepare_context', {
                        'goal':'Read this synthetic original completely', 'source_ids':[source['id']],
                        **({'operation_id':operation} if operation else {})})
                    if operation:
                        assert opened['operation_id'] == operation and opened['stage'] == 0
                    operation = opened['operation_id']
                    assert opened['mode']=='ordinary_mcp' and opened['budget_policy']=='advisory'
                    assert opened['next_action']=='continue_reading'
                    for _ in range(160):
                        step = await call(session, 'next_context_step', {'operation_id':operation})
                        if step.get('all_steps_processed'):
                            assert connection == 1
                            break
                        assert step['source_id'] == source['id'] and step['step_key'] not in keys
                        keys.append(step['step_key'])
                        content = step['content']
                        (pictures if content['kind'] == 'image' else pieces).append(content)
                        await call(session, 'checkpoint_context', {'operation_id':operation,
                            'step_key':step['step_key'], 'delivery_token':step['delivery_token'],
                            'result':{'facts':[], 'notes':'Synthetic frozen MCP fixture acknowledges this unit.'}})
                        if connection == 0 and len(keys) == (6 if is_pdf else 3):
                            break
                    else:
                        raise AssertionError('Synthetic original did not terminate within the page bound')
                    if connection == 1:
                        status = await call(session, 'operation_status', {'operation_id':operation})
                        assert status['stage'] == 0 and not status['checkpoint_required']
                        assert status['mode']=='ordinary_mcp' and status['budget_policy']=='advisory'
                        assert status['next_action']=='continue_reading'
                        assert status['materials']['steps'] == {'completed':len(keys)}
                        assert status['delivered_bytes'] > 64*1024
                        if is_pdf:
                            assert len(pieces) == 4 and len(pictures) == 4
                            assert 'FINAL_PAGE_RUBRIC' in pieces[-1]['text']
                            assert '第 4 页' in pictures[-1]['locator']
                            evidence['four_page_pdf'] = {'text_pages':4, 'native_image_pages':4,
                                'last_page_marker':True, 'resumed_before_page_four':True}
                        else:
                            assert ''.join(piece['text'] for piece in pieces) == text and not pictures
                            assert status['tool_calls'] > 128 and len(keys) > 64
                            seen, cursor = [], None
                            for _ in range(100):
                                page = await call(session, 'query_context', {'operation_id':operation,
                                    'collection':'facts', 'cursor':cursor})
                                seen.extend(item['step_key'] for item in page['items'])
                                cursor = page['next_cursor']
                                if cursor is None:
                                    assert page['complete']
                                    break
                            else:
                                raise AssertionError('Synthetic saved facts did not finish paging')
                            assert sorted(seen) == sorted(keys)
                            evidence['long_text'] = {'complete_character_match':True, 'steps':len(keys),
                                'tool_calls':status['tool_calls'], 'delivered_bytes':status['delivered_bytes'],
                                'saved_facts_complete':True}
    # Exercise the shipped batch module, not just its registered names. Both
    # response loss and receipt loss use the same durable operation/step ledger.
    batch_evidence = []
    for source, is_pdf in zip(sources, (False, True)):
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                listed = await session.list_tools()
                assert {'read_material_batch', 'checkpoint_context_batch', 'read_context_batch'} <= {tool.name for tool in listed.tools}
                opened = await call(session, 'prepare_context', {
                    'goal':'Read the whole synthetic original in batches', 'source_ids':[source['id']]})
                operation = opened['operation_id']
                first = await call(session, 'read_material_batch', {'operation_id':operation})
                assert first['items'] and not first['all_steps_processed']
        keys, pieces, pictures = [], [], []
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                batch = await call(session, 'read_material_batch', {'operation_id':operation})
                assert batch['items'] == first['items']
                for number in range(100):
                    if batch['all_steps_processed']:
                        break
                    assert batch['items']
                    for item in batch['items']:
                        assert item['step_key'] not in keys
                        keys.append(item['step_key'])
                        content = item['content']
                        (pictures if content['kind'] == 'image' else pieces).append(content)
                    entries = [{'step_key':item['step_key'], 'delivery_token':item['delivery_token'], 'result':{}}
                               for item in batch['items']]
                    saved = await call(session, 'checkpoint_context_batch', {'operation_id':operation, 'items':entries})
                    assert saved['atomic'] and saved['acknowledged'] == len(entries)
                    if number == 0:
                        repeated = await call(session, 'checkpoint_context_batch', {'operation_id':operation, 'items':entries})
                        assert repeated['reused_count'] == len(entries)
                    batch = await call(session, 'read_material_batch', {'operation_id':operation})
                else:
                    raise AssertionError('Frozen batch reader failed to finish the synthetic original')
                views = await call(session, 'read_context_batch', {'operation_id':operation, 'requests':[
                    {'collection':'facts', 'view':'facts'}, {'id':source['id'], 'version':source['version']}]})
                assert views['requests_complete'] and views['items'][0]['result']['complete']
                assert not views['items'][0]['result']['items']  # Empty acknowledgements are not reread as facts.
                assert views['items'][1]['result']['item']['id'] == source['id']
                status = await call(session, 'operation_status', {'operation_id':operation})
                assert status['materials']['steps'] == {'completed':len(keys)}
                if is_pdf:
                    assert len(pieces) == len(pictures) == 4 and 'FINAL_PAGE_RUBRIC' in pieces[-1]['text']
                else:
                    assert ''.join(piece['text'] for piece in pieces) == text and not pictures
                    assert status['tool_calls'] < 2*len(keys)
                batch_evidence.append({'kind':'pdf' if is_pdf else 'text', 'units':len(keys),
                    'calls':status['tool_calls'], 'native_images':len(pictures), 'complete_original':True,
                    'restart_replay':True, 'idempotent_batch_save':True, 'compact_facts':True})
    evidence['batch_transport'] = batch_evidence
    assert client.state() == before and client.query('jobs')['total'] == jobs_before
    evidence.update(business_revision_unchanged=True, no_model_jobs=True,
                    same_operation_after_mcp_restart=True, passed=True)
    return evidence


async def verify_frozen_backup(client, params):
    vault = checked_path(client.data_dir.parent / 'incremental-backup', ROOT / '.build' / 'checks')
    vault.mkdir()
    async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
        await session.initialize()
        async def call(tool, args):
            response = await session.call_tool(tool, args)
            assert not response.is_error, response.content
            return response.structured_content

        summaries = []
        for _ in range(2):
            state = await call('query_business', {'name':'state'})
            receipt = await call('execute_command', {'name':'backup','payload':{'target_dir':str(vault)},
                'epoch':state['epoch'],'expected_revision':state['revision'],'request_id':str(uuid.uuid4())})
            assert len(json.dumps(receipt).encode()) < 4096
            saved = receipt['result']
            assert saved['state'] == 'complete' and 'manifest' not in saved
            summaries.append(saved)
        first, second = summaries
        assert first['id'] != second['id'] and first['report']['copied_objects'] > 0
        assert second['report']['copied_objects'] == second['report']['copied_bytes'] == 0
        assert second['report']['reused_objects'] == first['report']['asset_count']
        page = await call('query_business', {'name':'backup_manifest',
            'params':{'path':second['path'],'section':'originals','offset':1,'limit':2}})
        assert page['total'] == second['report']['original_count'] and page['total'] >= 2
        assert len(page['items']) == min(2, page['total'] - 1)
        selection = {'target_dir':str(vault),'snapshots':[first['id']]}
        preview = await call('query_business', {'name':'preview_backup_prune','params':selection})
        assert preview['snapshots'] == 1 and preview['objects'] == 0
        for saved in summaries:
            assert {p.name for p in Path(saved['path']).iterdir()} == {'database.sqlite3','manifest.json'}
        state = await call('query_business', {'name':'state'})
        await call('execute_command', {'name':'prune_backup','payload':{**selection,'confirm':True},
            'epoch':state['epoch'],'expected_revision':state['revision'],'request_id':str(uuid.uuid4())})
        verified = await call('query_business', {'name':'verify_backup','params':{'path':second['path']}})
        assert verified['valid'] and verified['verified_objects'] == second['report']['asset_count']
        return {'snapshots':2,'registered_and_unregistered_paths':page['total'],
                'second_copied_bytes':0,'reused_objects':second['report']['reused_objects'],
                'compact_receipts':True,'paged_manifest':True,'two_file_snapshots':True,
                'retained_snapshot_verified_after_prune':True}


async def verify_frozen_agent_profiles(client, executable, data, environment):
    """Actual frozen config/stdio/self-check paths, no external Agent accounts."""
    before = client.state()
    exported = subprocess.run([str(executable), '--data-dir', str(data), '--mcp-config', 'antigravity'],
        env=environment, capture_output=True, timeout=45,
        creationflags=subprocess.CREATE_NO_WINDOW)
    assert exported.returncode == 0, exported.stderr
    config = json.loads(exported.stdout)
    name, entry = next(iter(config['mcpServers'].items()))
    assert name.startswith('personal_management_stable_')
    assert Path(entry['command']).resolve() == executable.resolve()
    assert entry['args'] == ['--mcp', '--data-dir', str(data), '--mcp-client', 'antigravity']
    assert 'PYTHONPATH' not in entry.get('env', {})
    checked = subprocess.run([str(executable), '--data-dir', str(data), '--check-mcp', 'antigravity'],
        env=environment, capture_output=True, timeout=60,
        creationflags=subprocess.CREATE_NO_WINDOW)
    assert checked.returncode == 0, checked.stdout + checked.stderr
    probe = json.loads(checked.stdout)
    assert probe['ok'] and probe['service_contract']['channel'] == 'stable'
    assert probe['external_agent_verified'] is False and not probe['managed_discussions']
    assert client.state() == before
    barrier = asyncio.Barrier(3)
    request_id = 'frozen-shared-' + __import__('uuid').uuid4().hex
    async def worker(profile):
        params = StdioServerParameters(command=str(executable),
            args=['--mcp', '--data-dir', str(data), '--mcp-client', profile], env=environment)
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                names = {tool.name for tool in (await session.list_tools()).tools}
                assert ('begin_discussion' in names) == (profile == 'codex')
                state = await session.call_tool('query_business', {'name': 'state'})
                assert not state.is_error and state.structured_content['epoch'] == before['epoch']
                await barrier.wait()
                created = await session.call_tool('create_entity', {'type':'task',
                    'title':'Synthetic shared packaged MCP task','request_id':request_id,
                    'epoch':before['epoch'],'expected_revision':before['revision']})
                assert not created.is_error, created.content
                invalid = await session.call_tool('update_entity', {'id':'missing-fields'})
                assert invalid.is_error
                alive = await session.call_tool('query_business', {'name':'state'})
                assert not alive.is_error
                return created.structured_content
    results = await asyncio.wait_for(asyncio.gather(*(worker(p) for p in ('codex','antigravity','generic'))), 60)
    assert len({r['result']['entity']['id'] for r in results}) == 1
    assert sum(not r['replayed'] for r in results) == 1
    assert client.query('receipt', request_id=request_id)['found']
    assert client.state()['revision'] == before['revision'] + 1
    return {'frozen_config':True,'source_environment_required':False,'readonly_probe':True,
            'three_client_profiles':True,'one_committed_write':True,'invalid_call_isolated':True,
            'service_survives_mcp_exit':True,'external_agent_verified':False}


async def main(work_dir, report_path):
    root = require_test_workspace(work_dir) / 'package'
    root.mkdir(parents=True)
    data = root / 'data'
    environment = dict(os.environ)
    environment['PERSONAL_MANAGEMENT_NO_TRAY'] = '1'
    environment.pop('PYTHONPATH', None)
    environment.pop('VIRTUAL_ENV', None)
    report = {'synthetic_only': True, 'package': str(EXE.parent), 'data_dir': str(data)}
    try:
        result = subprocess.run([str(EXE), '--diagnose', '--data-dir', str(data)], capture_output=True, encoding='utf-8', errors='replace', env=environment, timeout=30, creationflags=subprocess.CREATE_NO_WINDOW)
        if result.returncode:
            raise RuntimeError(result.stderr or result.stdout)
        client = Client(data, autostart=False)
        report['sqlite_version'] = client.query('diagnostics')['sqlite_version']
        assert report['sqlite_version']
        shim = EXE.with_name('PersonalManagementCodex.exe')
        assert not shim.exists(), 'Retired desktop adapter in the current package'
        connection = client.query('codex_connection')
        assert connection['ready'] is False and 'token' not in connection
        assert connection.get('state')=='disabled'
        report['desktop_connection_adapter'] = {'legacy_adapter_packaged':shim.exists(),
            'disabled_until_enabled':connection['state']=='disabled','no_secrets_in_status':'token' not in connection}
        report['fresh_empty'] = client.state()['counts'] == {}
        report['diagnostic'] = json.loads(result.stdout)
        runtime = json.loads((data/'runtime.json').read_text('utf-8'))
        service = psutil.Process(runtime['pid'])
        report['frozen_service'] = Path(service.exe()).name == EXE.name
        verify_report = root / 'frozen-gui.json'
        before_onboarding = client.state()['revision']
        gui = subprocess.Popen([str(GUI), '--data-dir', str(data), '--verify-ui', str(verify_report)], env=environment, creationflags=subprocess.CREATE_NO_WINDOW)
        time.sleep(1)
        gui_process = psutil.Process(gui.pid)
        report['service_private_bytes_snapshot'] = getattr(service.memory_info(),'private',service.memory_info().rss)
        report['gui_private_bytes_snapshot'] = getattr(gui_process.memory_info(),'private',gui_process.memory_info().rss)
        gui.wait(timeout=30)
        report['gui'] = json.loads(verify_report.read_text('utf-8'))
        assert report['gui']['loaded'] and report['gui']['visible']
        assert gui.returncode == 0 and report['gui']['onboarding']['passed']
        # The promoted workbench adds independent habits and assistant entries.
        assert report['gui']['onboarding']['steps'] == 9 and report['gui']['onboarding']['progress_saved']
        assert client.state()['revision'] == before_onboarding
        report['fresh_empty_after_gui'] = client.state()['counts'] == {}
        skills=client.query('skills')['items'];assert any(x['id']=='course-notes' and x['instructions'] for x in skills)
        report['packaged_notes_skill']=True
        params = StdioServerParameters(command=str(EXE), args=['--mcp','--data-dir',str(data)], env=environment)
        async with stdio_client(params) as (read,write):
            async with ClientSession(read,write) as session:
                await session.initialize()
                tools = await session.list_tools()
                report['mcp_tools'] = [t.name for t in tools.tools]
                response = await session.call_tool('query_business', {'name':'state','params':{}})
                assert not response.is_error, response
        assert client.state()['counts'] == {}
        habit_state=client.state()
        habits=client.query('habits_overview')
        assert habits['summary']['preparation_total']==0 and not habits['reminders']['daily']['enabled']
        assert habits['rules']['total']==0 and client.state()==habit_state
        report['habits_readonly_empty']=True
        home=client.query('dashboard',date='2030-01-01')
        assert home['weekday']=='星期二' and len(home['days'])==7 and home['tasks']['total']==0
        assert client.state()==habit_state
        report['dashboard_readonly']=True
        state = client.state()
        assert client.query('daily_review',date='2030-01-01')['needs_codex']
        target=client.command('create',{'type':'task','title':'Synthetic packaged task'})['result']['entity']
        plan=client.command('create_plan',{'date':'2030-01-01','mode':'no_precise_time','blocks':[{'target_id':target['id'],'minutes':20}]})['result']['entity']
        payload={'date':'2030-01-01','plan_id':plan['id'],'plan_version':plan['version'],'answers':[{'target_id':target['id'],'result':'incomplete'}]}
        client.command('submit_daily_review',payload)
        first=client.query('daily_review',date='2030-01-01')
        client.command('submit_daily_review',payload)
        again=client.query('daily_review',date='2030-01-01')
        assert first['review_id']==again['review_id'] and again['summary']['incomplete']==1
        assert client.query('list',type='feedback')['total']==1
        assert client.query('list',type='checkin')['total']==0
        prefs={'daily':{'enabled':False,'time':'22:15'},'weekly':{'enabled':False,'weekday':5,'time':'19:45'},'timezone':'Asia/Shanghai'}
        client.command('set_review_preferences',prefs)
        client.command('set_review_preferences',prefs)
        assert client.query('list',type='schedule')['total']==2
        report['structured_review_and_settings']={'explicit_incomplete':True,'duplicate_feedback':False,'duplicate_reminders':False,'no_generated_checkins':True}
        quick=client.command('set_task_completion',{'target_id':target['id'],'target_version':target['version'],'business_date':'2030-01-01','result':'done'})
        assert client.query('daily_review',date='2030-01-01')['summary']['done']==1
        current=client.query('get',id=target['id'])['entity']
        client.command('set_task_completion',{'target_id':target['id'],'target_version':current['version'],'business_date':'2030-01-01','result':'incomplete'})
        assert client.query('daily_review',date='2030-01-01')['summary']['incomplete']==1
        report['quick_completion_review_link']=True
        owner=client.command('create',{'type':'course','title':'Synthetic packaged course'})['result']['entity']
        source_path=root/'synthetic-source.txt';source_path.write_text('Final exam 60 percent. Coursework 40 percent.',encoding='utf-8')
        source=client.command('add_source',{'owner_id':owner['id'],'kind':'file','path':str(source_path)})['result']['entity']
        source_path.unlink()
        assert 'Final exam' in client.query('source_content',id=source['id'])['text']
        readable=client.query('open_resource',id=source['id'])
        assert readable['exists'] and '原文件' in Path(readable['path']).parts
        folder=client.query('library_folder',owner_id=owner['id'])
        assert not folder['issues'] and Path(readable['path']).parent==Path(folder['path'])
        report['readable_originals']={'managed_original_exists':True,'owner_folder_exists':Path(folder['path']).is_dir(),'external_source_required':False}
        from PIL import Image
        scan_path=root/'synthetic-scan.pdf';Image.new('RGB',(200,280),'white').save(scan_path,'PDF')
        scan=client.command('add_source',{'owner_id':owner['id'],'kind':'file','path':str(scan_path)})['result']['entity']
        assert scan['data']['extraction']['images'],scan['data']['extraction']
        assert client.query('conversation',scope={'kind':'course','entity_id':owner['id']})['conversation'] is None
        client.command('settings',{'settings':{'charts':{'weekly_style':'rows'}}})
        assert client.query('settings')['settings']['charts']['weekly_style']=='rows'
        report['managed_sources_and_conversations']={'deleted_original_still_readable':True,'frozen_scan_pdf_renderer':True,'empty_conversation_read_only':True,'chart_preferences_persisted':True}
        anchor=client.command('create',{'type':'event','title':'Synthetic repeating lab','data':{'owner_id':owner['id'],'date':'2030-01-09','recurrence':'weekly','time_kind':'date_only'}})['result']['entity']
        rule=client.command('set_recurring_rule',{'anchor_id':anchor['id'],'title':'Prepare before lab','content':'Complete synthetic exercises','completion_gate':'Check all three exercises','days_before':2,'estimated_minutes':37,'effective_from':'2030-01-01','effective_until':'2030-02-01'})['result']['entity']
        for _ in range(2):client.command('materialize_recurring',{'rule_id':rule['id'],'start':'2030-01-07','end':'2030-01-07'})
        tasks=client.query('daily_tasks',date='2030-01-07');assert tasks['total']==1 and tasks['plan'] is None
        target=tasks['items'][0]
        plan=client.command('add_to_plan',{'date':'2030-01-07','target_id':target['id'],'plan_id':None,'plan_version':None})['result']['entity']
        assert client.query('daily_tasks',date='2030-01-07')['total']==0
        assert client.query('daily_review',date='2030-01-07')['summary']['unreported']==1
        assert client.query('recurring_rules',anchor_id=anchor['id'])['total']==1
        report['recurring_daily_flow']={'one_task_per_occurrence':True,'no_implicit_plan':True,'explicit_plan_then_review':True}
        habit_state=client.state();habits=client.query('habits_overview')
        assert habits['summary']['preparation_total']==1 and habits['preparations']['items'][0]['id']==rule['id']
        assert not habits['reminders']['daily']['enabled'] and client.state()==habit_state
        report['habits_readonly_configured']=True
        table=client.command('apply_timetable',{'title':'Synthetic packaged timetable','semester_start':'2030-01-07','semester_end':'2030-02-10','timezone':'Asia/Shanghai','week_numbering':'teaching','recess_weeks':['2030-01-21'],'source_text':'Synthetic user-confirmed course schedule','rows':[{'key':'lab','title':'Synthetic even-week lab','weekday':2,'start':'14:00','end':'16:00','teaching_weeks':[2,4],'owner_id':owner['id']}]})['result']
        event_id=table['rows'][0]['id']
        assert not any(e['id']==event_id for e in client.query('plan_context',date='2030-01-09')['hard_events'])
        assert any(e['id']==event_id for e in client.query('plan_context',date='2030-01-16')['hard_events'])
        assert len(client.query('timetable_week',week_start='2030-01-14',timetable_id=table['entity']['id'])['events'])==1
        assert client.query('timetables',id=table['entity']['id'])['rows'][0]['id']==event_id
        report['packaged_timetable']={'same_fixed_constraints':True,'even_weeks_only':True,'readable_week_view':True}
        assert not any(e['id']==event_id for e in client.query('plan_context',date='2030-01-23')['hard_events'])
        assert not any(e['id']==event_id for e in client.query('plan_context',date='2030-01-30')['hard_events'])
        assert any(e['id']==event_id for e in client.query('plan_context',date='2030-02-06')['hard_events'])
        assert client.query('timetable_week',week_start='2030-01-28',timetable_id=table['entity']['id'])['week_number']==3
        report['packaged_timetable']['recess_excludes_teaching_week']=True
        duplicate=client.command('create',{'type':'timetable','title':table['entity']['title'],'data':{'semester_start':'2030-01-07','semester_end':'2030-02-10','timezone':'UTC'}})['result']
        assert duplicate['reused'] and duplicate['entity']['id']==table['entity']['id'] and duplicate['entity']['data']['timezone']=='Asia/Shanghai'
        report['packaged_timetable']['same_name_range_reuses_snapshot']=True
        trash=client.command('create',{'type':'task','title':'Synthetic disposable task'})['result']['entity']
        removed=client.command('delete_task',{'id':trash['id'],'version':trash['version']})['result']['entity'];assert removed['archived']
        restored=client.command('restore_task',{'id':removed['id'],'version':removed['version']})['result']['entity'];assert not restored['archived']
        report['task_delete_restore']=True

        from reportlab.pdfgen import canvas
        timetable_pdf=root/'synthetic-timetable.pdf';document=canvas.Canvas(str(timetable_pdf),pagesize=(600,400))
        document.drawString(40,350,'Synthetic timetable Monday Wednesday')
        document.drawString(40,300,'09:00 - 10:00 Math Physics');document.rect(35,280,450,60);document.showPage();document.save()
        timetabledoc=client.command('add_source',{'owner_id':table['entity']['id'],'kind':'file','path':str(timetable_pdf)})['result']['entity']
        extraction=timetabledoc['data']['extraction'];assert extraction['coverage']['extraction_status']=='complete' and not extraction['coverage']['analysis_complete'] and len(extraction['images'])==1
        report['packaged_timetable']['pdf_layout_worker']=True
        from openpyxl import Workbook
        book=Workbook();sheet=book.active;sheet.append(['Week','Class']);sheet.append([1,'Synthetic tutorial'])
        xlsx=root/'synthetic-schedule.xlsx';book.save(xlsx);book.close()
        spreadsheet=client.command('add_source',{'owner_id':table['entity']['id'],'kind':'file','path':str(xlsx)})['result']['entity']
        assert spreadsheet['data']['extraction']['coverage']['extraction_status']=='complete'
        content=client.query('source_content',id=spreadsheet['id'])
        assert 'Synthetic tutorial' in content['text']
        report['packaged_xlsx_reader']=True

        recovery=client.command('set_recovery_task',{'course_id':owner['id'],'title':'Synthetic missed lessons','completion_gate':'Complete lessons and exercises','unit':'lessons','total_quantity':8,'completed_quantity':3,'source_text':'Explicit synthetic 3 of 8','reason':'self_reported'})['result']['entity']
        progress=client.query('recovery_summary',course_id=owner['id'])['items'][0]['progress']
        assert progress['ratio']==3/8 and not progress['completion_confirmed']
        client.command('settings',{'settings':{'appearance':{'theme':'dark','font_size':18}}})
        settings=client.query('settings')['settings'];assert settings['appearance']['theme']=='dark' and settings['appearance']['font_size']==18
        dark_report=root/'frozen-dark-gui.json'
        dark_gui=subprocess.Popen([str(GUI),'--data-dir',str(data),'--verify-ui',str(dark_report)],env=environment,creationflags=subprocess.CREATE_NO_WINDOW)
        dark_gui.wait(timeout=30);assert dark_gui.returncode==0
        report['dark_gui']=json.loads(dark_report.read_text('utf-8'));assert report['dark_gui']['loaded'] and report['dark_gui']['visible'] and report['dark_gui']['appearance']['theme']=='dark' and report['dark_gui']['font_pixel_size']==18
        assert report['dark_gui']['onboarding']['passed']
        report['recovery_and_appearance']={'three_of_eight':True,'not_auto_completed':True,'dark_large_font_saved':True}
        receipt = client.command('create_artifact_job', {'kind':'docx','relative_path':'synthetic.docx','title':'合成文档','content':'仅用于发布包测试。'})
        job_id = receipt['result']['job']['id']
        deadline = time.monotonic()+25
        while time.monotonic()<deadline:
            job = client.query('job',id=job_id)['job']
            if job['status'] in ('completed','failed'):
                break
            time.sleep(.1)
        assert job['status']=='completed', job
        report['frozen_document_worker'] = job['result']['metadata']['validation']
        report['mcp_generic_plan_revision'] = await verify_frozen_mcp_plan_revision(client, params)
        report['mcp_material_continuation'] = await verify_frozen_mcp_material_continuation(client, params)
        report['mcp_incremental_backup'] = await verify_frozen_backup(client, params)
        report['mcp_client_profiles'] = await verify_frozen_agent_profiles(client, EXE, data, environment)
        report['service_survives_both_entrances'] = service.is_running()
        report['passed'] = True
    except Exception as error:
        report['passed'] = False
        report['error'] = repr(error)
        raise
    finally:
        report_path = checked_path(report_path, ROOT / '.build' / 'checks')
        report_path.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
        if (data/'runtime.json').exists():
            runtime=json.loads((data/'runtime.json').read_text('utf-8'))
            try:
                p=psutil.Process(runtime['pid'])
                if '--service' in p.cmdline() and str(data) in p.cmdline():
                    p.terminate()
                    p.wait(timeout=5)
            except psutil.NoSuchProcess:
                pass
        print(json.dumps(report,ensure_ascii=False,indent=2))

if __name__=='__main__':
    parser = argparse.ArgumentParser(description='Internal package check; normally use packaging/check.py package')
    parser.add_argument('--work-dir', type=Path, required=True)
    parser.add_argument('--report', type=Path, required=True)
    args = parser.parse_args()
    asyncio.run(main(args.work_dir, args.report))
