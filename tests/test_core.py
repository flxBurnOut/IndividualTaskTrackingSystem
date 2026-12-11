"""Observable business behavior with isolated synthetic data only."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import tempfile
import unittest
import uuid

from management.core import Core
from management.schemas import BusinessError


class CoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.core = Core(self.root / "space")

    def cmd(self, name, payload, *, core=None, request_id=None, state=None):
        core = core or self.core
        state = state or core.query("state")
        return core.command(name, payload, request_id=request_id or str(uuid.uuid4()), epoch=state["epoch"], expected_revision=state["revision"])

    def create(self, type="task", title="Synthetic task", **kwargs):
        return self.cmd("create", {"type": type, "title": title, **kwargs})["result"]["entity"]

    def assert_command_error(self, code, name, payload, **kwargs):
        before = self.core.query("state")["revision"]
        with self.assertRaises(BusinessError) as raised:
            self.cmd(name, payload, **kwargs)
        self.assertEqual(raised.exception.code, code)
        self.assertEqual(self.core.query("state")["revision"], before)

    def plan(self, blocks, **kwargs):
        return self.cmd("create_plan", {"date": "2030-01-10", "mode": "standard", "blocks": blocks, **kwargs})["result"]["entity"]

    def feedback(self, target, dimensions, **kwargs):
        return self.cmd("record_feedback", {"target_id": target["id"], "business_date": "2030-01-09", "dimensions": dimensions, "source_text": "Synthetic explicit response", **kwargs})["result"]["entity"]

    def test_term_edit_membership_empty_delete_and_noncurrent_open_courses(self):
        old = self.cmd('create_academic_term', {'title':'First','start':'2030-01-08','end':'2030-04-02'})['result']['term']
        other = self.cmd('create_academic_term', {'title':'Second'})['result']['term']
        course = self.create('course', 'Open course', term_id=old['id'])
        self.cmd('update_academic_term', {'id':old['id'], 'title':'Updated', 'start':'2030-01-09'})
        data = self.core.query('get',id=course['id'])['entity']['data']
        self.assertEqual((data['term'], data['semester_start'], data['semester_end']), ('Updated','2030-01-09','2030-04-02'))
        self.assert_command_error('academic_not_empty', 'delete_academic_term', {'id':old['id']})
        self.assert_command_error('academic_duplicate', 'update_academic_term', {'id':old['id'],'title':'Second'})
        self.assert_command_error('validation', 'update_academic_term', {'id':old['id'],'end':'2029-12-31'})
        self.cmd('switch_academic_term', {'course_ids':[], 'target_term_id':other['id'],
                 'preview_revision':self.core.query('state')['revision']})
        self.assertEqual([e['id'] for e in self.core.query('list',type='course',term_scope='other_open')['items']], [course['id']])
        self.cmd('delete_academic_term', {'id':other['id']})
        self.assertIsNone(self.core.query('academic_terms')['current_id'])
        self.assertEqual(len(self.core.query('academic_terms')['items']),1)

    def test_academic_switch_history_followup_and_undo(self):
        first=self.cmd('create_academic_term',{'title':'2030 S1'})['result']['term']['id']
        next_term=self.cmd('create_academic_term',{'title':'2030 S2'})['result']['term']['id']
        def switch(source,target,selected,keep):
            state=self.core.query('academic_preview',from_term_id=source,course_ids=selected)
            return self.cmd('switch_academic_term',{'preview_revision':state['revision'],'from_term_id':source,'target_term_id':target,
                            'course_ids':selected,'keep_ids':keep},state=state)
        switch(None,first,[],[])
        department=self.create('domain','Study')
        a=self.create('course','Graphics',term_id=first,parent_id=department['id'])
        b=self.create('course','Graphics',term_id=next_term,parent_id=department['id'])
        p=self.create('project','Research')
        hidden=self.create('task','Old work',parent_id=a['id'])
        keep=self.create('task','Pending mark',parent_id=a['id'])
        ongoing=self.create('task','Long project',parent_id=p['id'])
        self.assertEqual([e['id'] for e in self.core.query('list',type='course')['items']],[a['id']])
        self.assertEqual([e['id'] for e in self.core.query('list',type='course',parent_id=department['id'])['items']],[a['id']])
        file=self.root/'course.pdf'
        file.write_bytes(b'synthetic lecture')
        asset=self.cmd('import_asset',{'path':str(file),'owner_id':a['id']})['result']['entity']
        self.cmd('link',{'source_id':p['id'],'target_id':asset['id'],'kind':'uses'})
        preview=self.core.query('academic_preview',from_term_id=first,course_ids=[a['id']])
        self.assertEqual((preview['asset_count'],preview['shared_asset_count'],preview['total']),(1,1,2))
        self.assert_command_error('academic_followup','switch_academic_term',{'preview_revision':preview['revision'],'from_term_id':first,
             'target_term_id':next_term,'course_ids':[a['id']],'keep_ids':[ongoing['id']]})
        receipt=switch(first,next_term,[a['id']],[keep['id']])
        self.assertEqual([e['id'] for e in self.core.query('list',type='course')['items']],[b['id']])
        self.assertEqual(self.core.query('list',type='course',term_scope='history')['items'][0]['status'],'done')
        task_ids={t['id'] for t in self.core.query('task_pool')['items']}
        self.assertNotIn(hidden['id'],task_ids)
        self.assertTrue({keep['id'],ongoing['id']}<=task_ids)
        self.assertEqual(self.core.query('get',id=hidden['id'])['entity']['status'],'active')
        after=self.create('note','New term lecture notes',parent_id=b['id'])
        mark=self.create('assessment','Late grade',parent_id=a['id'])
        self.cmd('undo_academic_switch',{'switch_id':receipt['request_id']})
        self.assertEqual(self.core.query('academic_terms')['current_id'],first)
        self.assertEqual(self.core.query('get',id=a['id'])['entity']['status'],'active')
        for e in (asset,after,mark):self.assertEqual(self.core.query('get',id=e['id'])['entity']['id'],e['id'])

    def test_sqlite_wal_patch_boundaries(self):
        import sqlite3
        from unittest.mock import patch
        from management.storage import Store
        for minor, last_rejected, first_accepted in ((44, 5, 6), (50, 6, 7), (51, 2, 3)):
            with self.subTest(minor=minor):
                with patch.object(sqlite3, 'sqlite_version_info', (3, minor, last_rejected)):
                    with self.assertRaises(BusinessError) as failure:
                        Store(self.root / f'unsupported-{minor}')
                    self.assertEqual(failure.exception.code, 'sqlite_version')
                with patch.object(sqlite3, 'sqlite_version_info', (3, minor, first_accepted)):
                    with Store(self.root / f'supported-{minor}').connect() as connection:
                        self.assertEqual(connection.execute('PRAGMA quick_check').fetchone()[0], 'ok')

    def test_academic_legacy_membership_and_large_link_pages(self):
        a=self.create('course','Legacy course',data={'term':'S1','semester_start':'2030-01-07','semester_end':'2030-05-01'})
        t=self.create('timetable','Legacy table',data={'semester_start':'2030-01-07','semester_end':'2030-05-01'})
        unknown=self.create('course','Unknown')
        with self.core.store.connect() as c:
            c.execute("DELETE FROM meta WHERE key='academic_initialized'")
        core=Core(self.core.root)
        cur=core.query('academic_terms')['current_id']
        self.assertEqual(core.query('get',id=t['id'])['entity']['academic_term_id'],cur)
        self.assertEqual(core.query('list',type='course',term_scope='unassigned')['items'][0]['id'],unknown['id'])
        with core.store.connect() as c:
            c.execute('BEGIN')
            for i in range(1183):
                child=core._create(c,{'type':'note','title':f'Link {i}'},'synthetic')
                c.execute("INSERT INTO links VALUES (?,?,?,'uses','2030-01-01')",(f'L{i:04}',a['id'],child['id']))
            c.commit()
        detail=core.query('get',id=a['id'])
        self.assertEqual((detail['links_total'],detail['links_next_offset']),(1183,500))
        rows=list(detail['links'])
        offset=detail['links_next_offset']
        while offset is not None:
            page=core.query('entity_links',id=a['id'],limit=500,offset=offset,links_revision=detail['links_revision'])
            rows.extend(page['items']);offset=page['next_offset']
        self.assertEqual(len({r['id'] for r in rows}),1183)

    def test_business_space_starts_empty_without_user_records(self):
        state = self.core.query("state")
        self.assertEqual(state["counts"], {})
        self.assertEqual(state["revision"], 0)
        self.assertEqual(self.core.query("list")["total"], 0)
        self.assertFalse(self.core.query("settings")["settings"]["ai"]["enabled"])
        self.assertEqual(self.core.query("jobs")["items"], [])

    def test_persistent_second_client_and_stale_revision(self):
        stale = self.core.query("state")
        task = self.create()
        another = Core(self.root / "space")
        self.assertEqual(another.query("get", id=task["id"])["entity"]["title"], task["title"])
        self.cmd("create", {"type": "task", "title": "Independent"}, core=another, state=stale)
        self.assertEqual(self.core.query("list")["total"], 2)

    def test_idempotency_retry_survives_later_commits_but_payload_change_rejected(self):
        state, rid = self.core.query("state"), str(uuid.uuid4())
        payload = {"type": "task", "title": "Once"}
        first = self.cmd("create", payload, request_id=rid, state=state)
        self.create(title="Later")
        retry = self.cmd("create", payload, request_id=rid, state=state)
        self.assertTrue(retry["replayed"])
        self.assertEqual(retry["result"], first["result"])
        self.assert_command_error("idempotency_conflict", "create", {**payload, "title": "Different"}, request_id=rid)
        self.assertEqual(self.core.query("list")["total"], 2)

    def test_distinct_creations_from_same_snapshot_can_both_commit(self):
        state = self.core.query("state")
        def call(i):
            try:
                return self.cmd("create", {"type": "task", "title": str(i)}, state=state)
            except BusinessError as e:
                return e.code
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(call, [1, 2]))
        self.assertEqual(sum(isinstance(r, dict) for r in results), 2)

    def test_entity_version_rejects_old_editor_even_with_fresh_global_state(self):
        task = self.create()
        self.cmd("update", {"id": task["id"], "version": 1, "patch": {"title": "New"}})
        self.assert_command_error("entity_conflict", "update", {"id": task["id"], "version": 1, "patch": {"title": "Old editor"}})

    def test_concurrent_tasks_and_related_parent_respect_editor_snapshot(self):
        parent = self.create('project', 'Shared project')
        a, b = [self.create(title=title, parent_id=parent['id']) for title in ('A','B')]
        state = self.core.query('state')
        def edit(record, title, snapshot):
            return self.cmd('update', {'id':record['id'],'version':record['version'],'patch':{'title':title}}, state=snapshot)
        edit(a, 'first editor', state)
        edit(b, 'second editor', state)
        with self.assertRaises(BusinessError) as conflict:
            edit(a, 'stale editor', state)
        self.assertEqual(conflict.exception.details['id'], a['id'])
        self.assertEqual(self.core.query('get', id=a['id'])['entity']['title'], 'first editor')
        state = self.core.query('state')
        edit(parent, 'changed project', state)
        with self.assertRaises(BusinessError) as dependency:
            self.cmd('create', {'type':'task','title':'Child','parent_id':parent['id']}, state=state)
        self.assertEqual(dependency.exception.details['id'], parent['id'])
        self.assert_command_error('revision_conflict','create_plan',
                                  {'date':'2030-01-10','mode':'standard','blocks':[]}, state=state)

    def test_parent_cycle_wrong_parent_and_archive_children(self):
        a = self.create("domain", "A")
        b = self.create("domain", "B", parent_id=a["id"])
        self.assert_command_error("cycle", "move", {"id": a["id"], "version": 1, "parent_id": b["id"]})
        self.assert_command_error("active_children", "archive", {"id": a["id"], "version": 1, "archived": True})
        task = self.create()
        self.assert_command_error("parent_type", "move", {"id": a["id"], "version": 1, "parent_id": task["id"]})

    def test_depth_checks_entire_moved_subtree(self):
        chain = [self.create("domain", "Root")]
        for i in range(31):
            chain.append(self.create("domain", str(i), parent_id=chain[-1]["id"]))
        self.assert_command_error("depth", "create", {"type": "domain", "title": "Too deep", "parent_id": chain[-1]["id"]})
        new_parent = self.create("domain", "New root")
        self.assert_command_error("depth", "move", {"id": chain[0]["id"], "version": 1, "parent_id": new_parent["id"]})

    def test_dependency_dag_and_checklist_promotion(self):
        a, b = self.create(title="A"), self.create(title="B")
        self.cmd("link", {"source_id": a["id"], "target_id": b["id"], "kind": "depends_on"})
        self.assert_command_error("cycle", "link", {"source_id": b["id"], "target_id": a["id"], "kind": "depends_on"})
        check = self.create("checklist", "Small step", parent_id=a["id"])
        self.assert_command_error("validation", "link", {"source_id": check["id"], "target_id": b["id"], "kind": "depends_on"})
        promoted = self.cmd("promote_checklist", {"id": check["id"], "version": 1})["result"]["entity"]
        self.assertEqual(promoted["id"], check["id"])
        self.assertEqual(promoted["type"], "task")

    def test_feedback_dimensions_are_independent_and_unknown_minutes_omitted(self):
        task = self.create()
        feedback = self.feedback(task, {"attendance": "attended", "submission": "not_submitted"})
        self.assertEqual(feedback["data"]["dimensions"], {"attendance": "attended", "submission": "not_submitted"})
        self.assertNotIn("actual_minutes", feedback["data"]["dimensions"])
        review = self.core.query("review", start="2030-01-09", end="2030-01-10")
        self.assertEqual(review["metrics"]["completed_daily_targets"], 0)
        self.assertEqual(review["metrics"]["mastery_verified"], 0)

    def test_cross_midnight_checkin_answer_uses_question_business_date(self):
        task = self.create()
        check = self.cmd("create_checkin", {"date": "2030-01-09", "target_ids": [task["id"]]})["result"]["entity"]
        self.assertEqual(self.core.query("list", type="feedback")["total"], 0)
        answered = self.cmd("respond_checkin", {"id": check["id"], "answers": [{"question_id": check["data"]["questions"][0]["id"], "dimensions": {"completion": "partial"}}], "source_text": "Reply after midnight"})["result"]
        self.assertEqual(answered["business_date"], "2030-01-09")
        self.assertEqual(answered["entities"][0]["data"]["business_date"], "2030-01-09")
        self.assert_command_error("validation", "respond_checkin", {"id": check["id"], "answers": [{"question_id": "wrong", "dimensions": {"completion": "done"}}], "source_text": "Not this question"})

    def test_feedback_correction_preserves_prior_and_counts_latest_minutes_once(self):
        task = self.create()
        first = self.feedback(task, {"actual_minutes": 40, "viewing": "viewed"})
        corrected = self.feedback(task, {"actual_minutes": 25}, supersedes_id=first["id"])
        self.assertEqual(self.core.query("list", type="feedback")["total"], 2)
        self.assertEqual(corrected["data"]["supersedes_id"], first["id"])
        self.assertEqual(self.core.query("review", start="2030-01-09", end="2030-01-09")["metrics"]["actual_minutes"], 25)
        other = self.create()
        self.assert_command_error("validation", "record_feedback", {"target_id": other["id"], "business_date": "2030-01-09", "dimensions": {"completion": "done"}, "source_text": "Correction", "supersedes_id": first["id"]})

    def test_feedback_invalid_dimensions_and_missing_source_are_atomic(self):
        task = self.create()
        self.assert_command_error("validation", "record_feedback", {"target_id": task["id"], "business_date": "2030-01-09", "dimensions": {"actual_minutes": -1}, "source_text": "No"})
        self.assert_command_error("source_required", "record_feedback", {"target_id": task["id"], "business_date": "2030-01-09", "dimensions": {"completion": "done"}, "source_text": ""})
        self.assertEqual(self.core.query("list", type="feedback")["total"], 0)

    def test_hard_event_overlap_and_unknown_event_time(self):
        task = self.create()
        self.create("event", "Class", data={"date": "2030-01-10", "start": "10:00", "end": "11:00", "hard": True})
        self.assert_command_error("schedule_conflict", "create_plan", {"date": "2030-01-10", "blocks": [{"target_id": task["id"], "start": "10:30", "end": "11:30"}]})
        self.create("event", "Unknown event", data={"date": "2030-01-10", "time_kind": "unknown"})
        self.assert_command_error("uncertain_time", "create_plan", {"date": "2030-01-10", "blocks": [{"target_id": task["id"], "start": "12:00", "end": "13:00"}]})
        plan = self.plan([{"target_id": task["id"], "minutes": 30}], mode="no_precise_time")
        self.assertTrue(plan["data"]["unknowns"])

    def test_recurrence_exception_only_removes_one_occurrence(self):
        self.create("event", "Weekly", data={"date": "2030-01-03", "start": "10:00", "end": "11:00", "recurrence": "weekly", "exceptions": {"2030-01-10": {"cancelled": True}}})
        self.assertEqual(len(self.core.query("plan_context", date="2030-01-10")["hard_events"]), 0)
        self.assertEqual(len(self.core.query("plan_context", date="2030-01-17")["hard_events"]), 1)

    def test_overnight_event_blocks_following_day(self):
        self.create("event", "Night", data={"date": "2030-01-09", "start": "23:00", "end": "01:00", "timezone": "Asia/Shanghai"})
        events = self.core.query("plan_context", date="2030-01-10")["hard_events"]
        self.assertEqual([(e["start_minute"], e["end_minute"]) for e in events], [(0, 60)])

    def test_completion_gate_and_capacity_not_silently_reduced(self):
        task = self.create(data={"completion_gate": "All three questions"})
        self.create("rule", "Capacity", data={"rule_kind": "capacity", "minutes": 30})
        self.assert_command_error("completion_gate", "create_plan", {"date": "2030-01-10", "blocks": [{"target_id": task["id"], "minutes": 20, "completion_gate": "One question"}]})
        self.assert_command_error("capacity", "create_plan", {"date": "2030-01-10", "blocks": [{"target_id": task["id"], "minutes": 60}]})
        plan = self.plan([{"target_id": task["id"], "minutes": 20}])
        self.assertEqual(plan["data"]["blocks"][0]["completion_gate"], "All three questions")
        self.assertTrue(plan["data"]["soft_estimates"])

    def test_dependency_requires_predecessor_before_dependent(self):
        before, after = self.create(title="Before"), self.create(title="After")
        self.cmd("link", {"source_id": after["id"], "target_id": before["id"], "kind": "depends_on"})
        self.assert_command_error("dependency", "create_plan", {"date": "2030-01-10", "blocks": [{"target_id": after["id"], "minutes": 20}]})
        plan = self.plan([{"target_id": before["id"], "minutes": 20}, {"target_id": after["id"], "minutes": 20}])
        self.assertEqual(len(plan["data"]["blocks"]), 2)

    def test_dependency_chronology_cannot_be_bypassed_by_array_order(self):
        before, after = self.create(title="Before"), self.create(title="After")
        self.cmd("link", {"source_id": after["id"], "target_id": before["id"], "kind": "depends_on"})
        self.assert_command_error("dependency", "create_plan", {"date": "2030-01-10", "blocks": [{"target_id": before["id"], "start": "12:00", "end": "13:00"}, {"target_id": after["id"], "start": "10:00", "end": "11:00"}]})

    def test_plan_cannot_move_fixed_event_itself_to_another_time(self):
        event = self.create("event", "Fixed", data={"date": "2030-01-10", "start": "10:00", "end": "11:00", "hard": True})
        self.assert_command_error("schedule_conflict", "create_plan", {"date": "2030-01-10", "blocks": [{"target_id": event["id"], "start": "14:00", "end": "15:00"}]})

    def test_no_precise_time_rest_and_old_plan_are_preserved(self):
        task = self.create()
        old = self.plan([{"target_id": task["id"], "minutes": 30}], mode="no_precise_time")
        new = self.plan([], mode="rest", supersedes_id=old["id"])
        self.assertEqual(new["data"]["supersedes_id"], old["id"])
        self.assertEqual(len(self.core.query("get", id=old["id"])["entity"]["data"]["blocks"]), 1)
        self.assert_command_error("validation", "create_plan", {"date": "2030-01-10", "mode": "no_precise_time", "blocks": [{"target_id": task["id"], "start": "10:00", "end": "11:00"}]})

    @staticmethod
    def module(version=1):
        return {"id": "research", "version": version, "api_version": 1,
                "fields": [{"target_type": "task", "id": "effort", "label": "Effort", "type": "integer"}],
                "types": [{"id": "research.sample", "label": "Sample", "section": "projects", "parent_types": [None, "project"], "fields": [{"id": "count", "label": "Count", "type": "integer"}]}],
                "rules": [{"target_type": "research.sample", "field": "count", "operator": "min", "value": 1}],
                "workflows": [{"id": "new_sample", "label": "New sample", "action": "create", "defaults": {"type": "research.sample", "title": "New sample", "data": {"count": 1}}}]}

    def test_four_extension_surfaces_share_capabilities_and_business_validation(self):
        self.cmd("install_module", {"manifest": self.module()})
        caps = self.core.query("capabilities")
        self.assertIn("research.sample", {t["id"] for t in caps["types"]})
        self.assert_command_error("rule_conflict", "create", {"type": "research.sample", "title": "Invalid", "data": {"count": 0}})
        sample = self.cmd("run_workflow", {"module_id": "research", "workflow_id": "new_sample", "input": {"title": "Actual sample"}})["result"]["entity"]
        self.assertEqual(sample["title"], "Actual sample")
        self.assertEqual(sample["data"]["count"], 1)
        self.cmd("disable_module", {"id": "research"})
        self.assertEqual(self.core.query("get", id=sample["id"])["entity"]["data"]["count"], 1)
        self.assert_command_error("read_only", "update", {"id": sample["id"], "version": 1, "patch": {"title": "Disabled edit"}})

    def test_disabled_extension_field_cannot_be_mutated_through_builtin_type(self):
        self.cmd("install_module", {"manifest": self.module()})
        task = self.create(data={"effort": 2})
        self.cmd("disable_module", {"id": "research"})
        self.assert_command_error("read_only", "update", {"id": task["id"], "version": 1, "patch": {"data": {"effort": 9}}})

    def test_breaking_extension_field_change_requires_migration(self):
        self.cmd("install_module", {"manifest": self.module()})
        self.create(data={"effort": 2})
        changed = self.module(version=2)
        changed["fields"] = []
        self.assert_command_error("migration_required", "install_module", {"manifest": changed})

    def test_undo_checks_later_entity_changes(self):
        receipt = self.cmd("create", {"type": "task", "title": "Original"})
        task = receipt["result"]["entity"]
        changed = self.cmd("update", {"id": task["id"], "version": 1, "patch": {"title": "Modified"}})
        self.assert_command_error("undo_conflict", "undo", {"request_id": receipt["request_id"]})
        restored = self.cmd("undo", {"request_id": changed["request_id"]})["result"]["entities"][0]
        self.assertEqual(restored["title"], "Original")
        self.assertEqual(restored["version"], 3)

    def test_incremental_backup_options_and_paging(self):
        import hashlib
        owner = self.create()
        reference = self.root / 'outside.txt'
        reference.write_bytes(b'synthetic external reference')
        ref = self.cmd('attach_local_file', {'owner_id':owner['id'], 'path':str(reference)})['result']['entity']
        chunk = self.core.resources.import_file(reference)
        with self.core.store.connect() as c:
            c.execute("INSERT INTO material_catalog(key,sha256,name,updated_at) VALUES ('k',?,'tmp.txt','now')", (chunk['sha256'],))
            c.execute("INSERT INTO material_chunks VALUES ('k',0,'text','1',?,?)", (chunk['sha256'], chunk['size']))
        base = self.root/'vault'
        base.mkdir()
        first = self.cmd('backup', {'target_dir': str(base)})['result']
        self.assertEqual(first['report']['asset_count'], 0)
        second = self.cmd('backup', {'target_dir':str(base), 'include_cache':True, 'include_references':True})['result']
        self.assertEqual(second['report']['asset_count'], 1)
        files = self.core.query('backup_manifest', path=second['path'], section='references')['items']
        self.assertEqual([f['id'] for f in files], [ref['id']])
        third = self.cmd('backup', {'target_dir':str(base), 'include_cache':True, 'include_references':True})['result']
        self.assertEqual(third['report']['copied_bytes'], 0)
        self.assertEqual(self.core.query('verify_backup', path=third['path'], sample=1)['verified_objects'], 1)
        target = self.root/'restored-references'
        self.cmd('restore_backup', {'path':second['path'], 'target_dir':str(target)})
        restored = Core(target)
        data = restored.query('get', id=ref['id'])['entity']['data']
        self.assertTrue(Path(data['local_path']).is_relative_to(target))
        self.assertEqual(hashlib.sha256(Path(data['local_path']).read_bytes()).hexdigest(), chunk['sha256'])

    def test_backup_restore_changes_epoch_and_cancels_pending_jobs(self):
        task = self.create()
        source = self.root / "synthetic.txt"
        source.write_text("Synthetic retained evidence", encoding="utf-8")
        asset = self.cmd("import_asset", {"path": str(source), "source_text": "Synthetic fixture"})["result"]["entity"]
        self.cmd("create_artifact_job", {"kind": "markdown", "relative_path": "report.md", "content": "Synthetic"})
        backup = self.cmd("backup", {})["result"]
        self.assertNotIn('manifest', backup)
        page = self.core.query('backup_manifest', path=backup['path'], section='assets', limit=1)
        self.assertEqual(len(page['items']), 1)
        summary = self.cmd('backup', {'summary_only':True})['result']
        self.assertNotIn('manifest', summary)
        self.assertTrue(summary['report']['valid'])
        target = self.root / "restored"
        self.cmd("restore_backup", {"path": backup["path"], "target_dir": str(target)})
        restored = Core(target)
        self.assertNotEqual(restored.query("state")["epoch"], self.core.query("state")["epoch"])
        self.assertEqual(restored.query("get", id=task["id"])["entity"]["title"], task["title"])
        self.assertTrue(restored.resources._blob(asset['data']['sha256']).is_file())
        self.assertTrue(all(j["status"] == "cancelled" for j in restored.query("jobs")["items"]))
        self.assertFalse((target / "runtime.json").exists())

    def test_export_exposes_only_user_bundle_members(self):
        source = self.root / "synthetic.txt"
        source.write_text("Evidence", encoding="utf-8")
        asset = self.cmd("import_asset", {"path": str(source)})["result"]["entity"]
        destination = self.root / "exported"
        self.cmd("export_asset", {"id": asset["id"], "target_dir": str(destination)})
        self.assertTrue((destination / "synthetic.txt").exists())
        self.assertFalse((destination / ".workspace.json").exists())


    def test_optional_location_paths_disambiguate_names_without_changing_default_list(self):
        first = self.create('domain', 'Work')
        second = self.create('domain', 'Study')
        project = self.create('project', 'Same name', parent_id=first['id'])
        course = self.create('course', 'Same name', parent_id=second['id'])
        nested = self.create('task', 'Same name', parent_id=project['id'])
        before = self.core.query('state')
        plain = self.core.query('list', search='Same name', limit=1)
        self.assertNotIn('location_path', plain['items'][0])
        ids = []; offset = 0
        while offset is not None:
            page = self.core.query('list', search='Same name', limit=1, offset=offset, include_path=True)
            self.assertEqual(page['total'], 3)
            self.assertEqual(len(page['items']), 1)
            item = page['items'][0]; ids.append(item['id'])
            self.assertTrue(item['location_path_complete'])
            self.assertEqual(item['location_path'][-1]['id'], item['id'])
            self.assertTrue(all(set(node) == {'id','type','title'} for node in item['location_path']))
            if item['id'] == nested['id']:
                self.assertEqual([node['id'] for node in item['location_path']], [first['id'],project['id'],nested['id']])
            elif item['id'] == course['id']:
                self.assertEqual([node['id'] for node in item['location_path']], [second['id'],course['id']])
            offset = page['next_offset']
        self.assertEqual(set(ids), {project['id'],course['id'],nested['id']})
        one = self.core.query('get', id=project['id'], include_path=True)['entity']
        self.assertEqual([node['id'] for node in one['location_path']], [first['id'],project['id']])
        self.assertEqual(self.core.query('get', id=project['id'])['entity'], project)
        self.assertEqual(self.core.query('state'), before)
        with self.assertRaises(BusinessError): self.core.query('list', include_path='yes')

    def test_location_path_bounds_cycles_without_loading_entity_bodies(self):
        from management.presentation import Presenter
        with self.core.store.connect() as connection:
            presenter = Presenter(self.core, connection)
            # Synthetic in-memory metadata exercises corrupt/oversized ancestry
            # without bypassing business interfaces to alter the test database.
            presenter.location_cache = {
                str(i): {'id':str(i),'title':'Node '+str(i),'type':'domain','parent_id':str(i+1)}
                for i in range(70)}
            bounded = presenter.location_path(presenter.location_cache['0'])
            self.assertEqual(len(bounded['location_path']), 64)
            self.assertFalse(bounded['location_path_complete'])
            presenter.location_cache['3']['parent_id'] = '0'
            cycle = presenter.location_path(presenter.location_cache['0'])
            self.assertEqual(len(cycle['location_path']), 4)
            self.assertFalse(cycle['location_path_complete'])
            self.assertEqual(presenter.cache, {})


if __name__ == "__main__":
    unittest.main()
