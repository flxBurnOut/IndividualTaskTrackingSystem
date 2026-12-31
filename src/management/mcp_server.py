"""Typed MCP tools backed exclusively by the independent business service."""
from __future__ import annotations
from . import __version__
from .branding import APP_NAME

import argparse
import hashlib
import json
from pathlib import Path
from typing import Annotated, Any, Literal, get_args

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import BaseModel, ConfigDict, Field
from .mcp_routing import DiscussionRouting, RoutedMCPServer, is_context_query
from .mcp_pages import PAGE_QUERIES, PageQuery, page as business_page, validate_request as validate_page_request


READ = ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False)
WRITE = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False)
from .assistant_guidance import MCP_INSTRUCTIONS as INSTRUCTIONS

QueryName = Literal[PageQuery, "state", "settings", "capabilities"]
CommandName = Literal[
    "adjust_plan","undo_plan_adjustment","review_change",
    "archive_history","restore_context_read","abandon_export","storage_file","clear_material_cache","clean_residual","rehearse_backup",
    "resolve_original",
    "prune_backup",
    "register_original", "create_academic_term", "update_academic_term", "delete_academic_term",
    "assign_academic_term", "switch_academic_term", "undo_academic_switch", "mark_academic_cleanup", "resume_context_operation",
    "attach_conversation",
    "set_task_completion", "revise_plan",
    "delete_task", "restore_task",
    "create_task_batch", "split_task",
    "apply_timetable",
    "set_recovery_task", "record_recovery_progress", "correct_recovery_scope",
    "add_to_plan", "set_recurring_rule", "materialize_recurring",
    "add_source", "refile_source", "send_message",
    "submit_daily_review", "set_review_preferences", "attach_local_file",
    "create", "update", "move", "archive", "link", "unlink", "record_feedback",
    "create_plan", "create_checkin", "respond_checkin", "save_review", "settings", "configure_codex",
    "install_module", "disable_module", "create_job", "cancel_job", "apply_proposal",
    "import_asset", "export_asset", "backup", "create_bundle", "restore_backup",
    "create_artifact_job", "adopt_artifact", "create_notebook_from_pdf", "run_workflow", "undo", "promote_checklist",
]


class FeedbackDimensions(BaseModel):
    model_config = ConfigDict(extra="forbid")
    completion: str | None = None
    attendance: str | None = None
    viewing: str | None = None
    submission: str | None = None
    mastery: str | None = None
    actual_minutes: float | None = Field(default=None, ge=0)


class PlanBlock(BaseModel):
    model_config = ConfigDict(extra="forbid")
    target_id: str
    start: str | None = None
    end: str | None = None
    minutes: Annotated[int, Field(strict=True, ge=1, le=1440)] | None = None
    completion_gate: str | None = None


class CheckinAnswer(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question_id: str
    dimensions: FeedbackDimensions


def _capability_error(code: str, message: str) -> ToolError:
    return ToolError(json.dumps({"code": code, "message": message}, ensure_ascii=False))


def _validated_capabilities(value: Any) -> dict[str, Any]:
    """Validate the service registry, never a presentation page of that registry."""
    if not isinstance(value, dict) or value.get("next_offset") is not None:
        raise _capability_error("capabilities_invalid", "业务能力目录不完整，无法判断操作是否已注册。")
    commands, extensions = value.get("commands"), value.get("code_extensions")
    if (not isinstance(commands, list)
            or any(not isinstance(name, str) or not name.strip() for name in commands)
            or len(commands) != len(set(commands))
            or not isinstance(extensions, list)
            or any(not isinstance(entry, dict) or entry.get("kind") not in ("command", "query")
                   or not isinstance(entry.get("name"), str) or not entry["name"].strip()
                   for entry in extensions)):
        raise _capability_error("capabilities_invalid", "业务能力目录缺少有效的命令或扩展索引，请重新连接后读取。")
    return value


def _capabilities_page(value: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
    """Bound public discovery independently from internal registration checks.

    The default page lists command/query names. A detail section without name
    lists identifiers; with name it returns a bounded JSON fragment. The catalog
    digest prevents joining pages across registry/module changes.
    """
    from .context_service import MAX_PAGE_BYTES, _fragment, size
    from .storage import encode

    value = _validated_capabilities(value)
    sections = {"types": "id", "code_extensions": "name", "workflows": "id", "modules": "id"}
    section, name = params.get("section", "index"), params.get("name")
    offset, limit = params.get("offset", 0), params.get("limit", 80)
    if (set(params) - {"section", "name", "offset", "limit", "version"}
            or not isinstance(section, str) or section not in {"index", *sections}
            or type(offset) is not int or offset < 0
            or type(limit) is not int or not 1 <= limit <= 100
            or name is not None and (not isinstance(name, str) or not name or section == "index")):
        raise _capability_error("capabilities_parameters", "能力目录参数无效；使用 section、name、offset、limit 和 version。")
    version = hashlib.sha256(encode(value).encode("utf-8")).hexdigest()
    if params.get("version") is not None and params["version"] != version:
        raise _capability_error("capabilities_changed", "能力目录已经变化，请从首页重新读取，不能拼接不同版本。")
    header = {key: value[key] for key in ("epoch", "revision", "api_version") if key in value}
    header.update(section=section, version=version, offset=offset)
    if section == "index":
        lists = {"commands": sorted(value["commands"]),
                 "queries": sorted(set(get_args(QueryName)) | {
                     entry["name"] for entry in value["code_extensions"] if entry["kind"] == "query"})}
        header.update(
            detail_sections=list(sections),
            instructions="命令和查询名称按 next_offset 分页，并传回 version。用 query_business(name='capabilities', "
                         "params={section:'types'}) 等读取详情名称索引，再加 name 读取单项 JSON；"
                         "详情需按 next_offset 拼接 json_fragment。扩展 name 为 kind:name，工作流为 module_id:id。"
                         "具体业务操作先 prepare_context，再 describe_action。")
    else:
        entries = value.get(section)
        if (not isinstance(entries, list) or any(not isinstance(entry, dict)
                or not isinstance(entry.get(sections[section]), str) or not entry[sections[section]]
                or section == "workflows" and not isinstance(entry.get("module_id"), str)
                for entry in entries)):
            raise _capability_error("capabilities_invalid", "业务能力详情目录不完整。")
        def identifier(entry):
            if section == "code_extensions":
                return entry["kind"] + ":" + entry["name"]
            if section == "workflows":
                return entry["module_id"] + ":" + entry["id"]
            return entry[sections[section]]
        indexed = {identifier(entry): entry for entry in entries}
        if len(indexed) != len(entries):
            raise _capability_error("capabilities_invalid", "业务能力详情名称重复，无法确定条目。")
        if name is not None:
            if name not in indexed:
                raise _capability_error("capability_not_found", "能力目录中没有该详情名称。")
            header["name"] = name
            if size(header) > MAX_PAGE_BYTES // 2:
                raise _capability_error("capabilities_budget", "能力条目标识超过单页预算。")
            fragment, following = _fragment(encode(indexed[name]), offset, MAX_PAGE_BYTES - size(header) - 256)
            return {**header, "json_fragment": fragment, "next_offset": following}
        lists = {"names": sorted(indexed)}
    total = max(map(len, lists.values()), default=0)
    if offset > total:
        raise _capability_error("capabilities_parameters", "能力目录读取位置无效，请使用上一页返回的位置。")
    end = min(offset + limit, total)
    while True:
        result = {**header, **{key: names[offset:end] for key, names in lists.items()},
                  "totals": {key: len(names) for key, names in lists.items()},
                  "next_offset": end if end < total else None}
        if size(result) <= MAX_PAGE_BYTES:
            return result
        if end <= offset + 1:
            raise _capability_error("capabilities_budget", "能力条目标识超过单页预算。")
        end -= 1


# These remain registered for saved clients. Only discovery is consolidated.
COMPATIBILITY = {
    'list_entities':'query_business(list)', 'get_entity':'query_business(get)',
    'review_period':'query_business(review)', 'planning_context':'prepare_context(scope.kind=daily_plan)',
    'create_checkin':'execute_command(create_checkin)', 'respond_checkin':'execute_command(respond_checkin)',
    'save_review':'execute_command(save_review)', 'context_coverage':'operation_status',
}

TOOL_HINTS = {
    'begin_context':'First each turn. Check binding. For ordinary chats pass view + params for a one-call read. Managed: begin_discussion instead.',
    'query_business':'Read list/get/review/daily_review/library_destinations etc. capabilities lists names and paged details. Follow next_offset or continuation.',
    'read_business_page':'Follow exact continuation. Join json_fragment in offset order, same version. Then follow business paging. Up to 65536 bytes.',
    'recover_receipt':'After uncertain writes look up the original request_id. Follow continuation before deciding to retry.',
    'create_entity':'Create a new object after checking duplicates and type fields. Use a stable request_id.',
    'update_entity':'Patch authorized fields with current id/version from get. For parent changes use move.',
    'record_feedback':'Save only explicitly reported dimensions with source text. A plan is not evidence.',
    'save_plan':'Create a day plan after checking constraints. For existing plans use execute_command(revise_plan).',
    'refile_source':'Move an original. First read library_destinations(id). Use owner-relative / paths. Check result.library and archive_cleanup.',
    'execute_command':'Ordinary authorized writes from capabilities, including checkins/reviews. Same request_id and content on retry. No scripts. Confirm scope for destructive actions.',
    'begin_discussion':'Managed only. Send exact current user text and a stable request_id. Use returned job, generation and allowed_commands.',
    'submit_candidate':'Managed only. Submit validated summary, unknowns, sources and actions for review. Does not apply changes.',
    'prepare_context':'Open or resume indexes for a goal. For planning use scope={kind:daily_plan,date}. Follow mode and next_action.',
    'query_context':'Page one collection with next_cursor. Filters: type/status/search/parent_id/date_from/date_to. Merge facts with view=facts.',
    'read_context_item':'Read an id, @goal/@skill/@schedule/@daily_review or dependencies:<id>. Continue next_offset with version, then parse joined JSON.',
    'next_context_step':'Next outstanding material step with evidence and token. Acknowledge only after analysis.',
    'read_material':'Read a specific source chunk or historical job. Prefer read_material_batch for sequential work.',
    'checkpoint_context':'Save one analyzed result or a summary. Echo delivery_token. Follow mode/next_action. Summary limit 4000 JSON bytes.',
    'read_material_batch':'Read up to 32 evidence units and 4 images. Analyze all, checkpoint each token, continue until all_steps_processed.',
    'checkpoint_context_batch':'Atomic batch of {step_key,delivery_token,result,expected_fingerprint?}. Same payload on retry. Omit summary to retain it.',
    'read_context_batch':'Up to 32 {id,offset?,version?} or {collection,filters?,cursor?,limit?,view?}. Continue each inner page AND next_request_index.',
    'operation_status':'Restore progress and coverage for the original operation. Follow mode and next_action.',
    'refresh_context':'Refresh stale evidence in place. Include new sources only if authorized.',
    'describe_action':'Read on-demand rules and payload fields for a candidate command. Join pages with version.',
    'validate_candidate':'Check proposal against current versions, evidence, dependencies and permissions without applying it.',
}


def _schema(value):
    """Remove generated labels, preserving fields literally named title, validators and defaults."""
    if isinstance(value,list):
        return [_schema(item) for item in value]
    if not isinstance(value,dict):
        return value
    return {key:_schema(item) for key,item in value.items()
            if not (key=='title' and isinstance(item,str))}


class BusinessMCPServer(RoutedMCPServer):
    full_catalog = False

    async def list_tools(self):
        # Leave the SDK's registered argument/result validators and annotations intact.
        if self.full_catalog:
            return await super().list_tools()
        return [tool.model_copy(update={'description':TOOL_HINTS.get(tool.name,tool.description),
                                       'input_schema':_schema(tool.input_schema)})
                for tool in await super().list_tools() if tool.name not in COMPATIBILITY]


def create_server(data_dir: str | Path, *, client: Any = None, client_profile: str = 'codex',
                  full_catalog: bool = False) -> MCPServer:
    if client_profile not in {'codex', 'antigravity', 'generic'}:
        raise ValueError('Unknown MCP client profile')
    instructions = INSTRUCTIONS
    if client_profile != 'codex':
        from .assistant_guidance import FIXED_SCHEDULE_REVIEW
        instructions = INSTRUCTIONS.split('如果当前会话关联软件事项')[0] + (
            '此连接仅提供通用 MCP 业务操作，不支持受管会话绑定、候选回传或主动派发助手。'
            '不要假设其他助手的会话身份或配置适用于本连接。\n'+FIXED_SCHEDULE_REVIEW)
    if client is None:
        from .client import Client
        client = Client(data_dir, entrance='mcp', mcp_client=client_profile)
    server = BusinessMCPServer("personal-management", title=APP_NAME, version=__version__, instructions=instructions, log_level="WARNING")
    server.full_catalog = full_catalog
    routing = DiscussionRouting(server, client, provider=client_profile)

    def raw_capabilities() -> dict[str, Any]:
        # No presentation paging or persistent context creation on this path.
        try:
            return _validated_capabilities(client.query("capabilities"))
        except Exception as exc:
            if hasattr(exc, "code"):
                raise ToolError(json.dumps({"code": exc.code, "message": str(exc),
                                           "details": getattr(exc, "details", {})}, ensure_ascii=False)) from exc
            raise

    def query(name: str, /, **params: Any) -> dict[str, Any]:
        try:
            if routing.is_managed():
                return routing.request('context' if is_context_query(name) else 'query', name=name, params=params)
            if name == "capabilities":
                return _capabilities_page(raw_capabilities(), params)
            value=client.query(name, **params)
            from .context_service import size,MAX_PAGE_BYTES,QUERY_NAMES
            if name in PAGE_QUERIES and size(value)>MAX_PAGE_BYTES:
                return business_page(name, params, value)
            if name not in QUERY_NAMES and name not in {'material_image','state','settings'} and size(value)>MAX_PAGE_BYTES:
                # query_business already authorized registered extension queries.
                # Preserve the actual view instead of replacing it with unrelated indexes.
                return business_page(name,params,value,registered=name not in get_args(QueryName))
            return value
        except Exception as exc:
            if hasattr(exc, "code"):
                raise ToolError(json.dumps({"code": exc.code, "message": str(exc), "details": getattr(exc, "details", {})}, ensure_ascii=False)) from exc
            raise

    def command(name: str, payload: dict, request_id: str, epoch: str, expected_revision: int) -> dict[str, Any]:
        routing.guard_write()
        if not request_id.strip() or len(request_id) > 128 or not epoch or expected_revision < 0:
            raise ToolError("写入必须使用唯一 request_id、最新上下文 epoch 和 revision。")
        try:
            return client.command(name, payload, request_id=request_id, epoch=epoch, expected_revision=expected_revision)
        except Exception as exc:
            if hasattr(exc, "code"):
                raise ToolError(json.dumps({"code": exc.code, "message": str(exc), "details": getattr(exc, "details", {})}, ensure_ascii=False)) from exc
            raise

    @server.tool(annotations=READ, structured_output=True)
    def begin_context(business_date: str | None = None,
                      view: Literal['state','get','list','daily_review','dashboard','task_pool','receipt','prepare_context'] | None = None,
                      params: dict[str,Any] | None = None) -> dict[str, Any]:
        """Start or resume any conversation using durable current state and capabilities.

        Optionally return today's data for an explicit ISO business date. Pending
        jobs and saved drafts are in the shared service, not this conversation.
        Read plan_context separately before planning. No hidden background AI.
        """
        if routing.is_managed():
            return routing.request('query', name='begin_context', params={'business_date': business_date})
        if (view and business_date is not None) or (params and view in (None,'state')):
            raise _capability_error('context_parameters','请单独指定 business_date 或使用 view 及对应 params。')
        state=query('state')
        if state.get('managed'):
            return state
        connection={'client_profile':client_profile,'managed_discussions':client_profile=='codex'}
        if view:
            if view=='state':
                return {**state,'connection':connection}
            args=params or {}
            if view=='prepare_context':
                if (set(args)-{'goal','scope','source_ids','read_mode'} or not isinstance(args.get('goal'),str)
                        or not isinstance(args.get('scope',{}),dict) or not isinstance(args.get('source_ids',[]),list)
                        or not all(isinstance(i,str) for i in args.get('source_ids',[]))
                        or args.get('read_mode','resumable') not in ('single','resumable')):
                    raise _capability_error('context_parameters','请提供 goal、可选的 scope、source_ids 与 read_mode。')
            result=query(view,**args)
            if result.get('managed'):
                return result
            return {'epoch':state['epoch'],'revision':state['revision'],'connection':connection,
                    'view':view,'result':result}
        envelope=query('prepare_context',read_mode='single',goal='读取当前个人事务',scope={'kind':'general',**({'date':business_date} if business_date else {})})
        return {**state,'context':envelope,'connection':connection}

    @server.tool(annotations=READ, structured_output=True)
    def query_business(name: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        """Read a supported business view. Discover types/fields with capabilities.

        capabilities returns a bounded command/query index. Follow next_offset
        with version; use params.section (types/code_extensions/workflows/modules)
        for detail names, then params.name for a paged JSON detail. Extension
        names use kind:name; workflow names use module_id:id. For action payloads
        use prepare_context then describe_action. list is also paged: follow
        next_offset; never claim the first page is complete. Large get/receipt/
        list/source_content responses use business-query-json/1: call the exact
        continuation tool/arguments, concatenate json_fragment from offset zero,
        then parse the original response. Only then use its business next_offset.
        receipt(request_id) reconciles an interrupted write without repeating it.
        library_destinations(owner_id, limit, offset) lists archive subfolders;
        pass id instead of owner_id to include an existing file's current location
        and version. Follow next_offset. Use these choices before add_source,
        import_asset or refile_source; folder ownership alone is not a destination.
        settings excludes secrets. This does not execute SQL or arbitrary code.
        """
        if name not in get_args(QueryName):
            if routing.is_managed():
                return query(name, **(params or {}))
            capabilities = raw_capabilities()
            registered = {entry["name"] for entry in capabilities["code_extensions"]
                          if entry.get("kind") == "query"}
            if name not in registered:
                raise ToolError(json.dumps({"code": "unknown_query", "message": "Query is not registered."}))
        return query(name, **(params or {}))

    @server.tool(annotations=READ, structured_output=True)
    def read_business_page(name: str, params: dict[str, Any],
                           offset: Annotated[int, Field(strict=True, ge=0)] = 0,
                           version: str | None = None,
                           byte_limit: Annotated[int, Field(strict=True, ge=2048, le=65536)] = 16384) -> dict[str, Any]:
        """Continue the exact ordinary business view. Use byte_limit=65536 to
        fetch more in one call; returned continuations retain this bounded size.
        Only builtin read views and currently registered query extensions are allowed.
        State/settings/capabilities retain their dedicated interfaces.

        Use the returned continuation arguments exactly, including explicit nulls
        and the original query's row/character offsets. Concatenate json_fragment
        in fragment_offset order from zero, then parse JSON once complete=true
        and continuation=null. Fragment offsets are not business next_offset.
        Changed results/queries/epochs reject continuation; restart the original
        read instead of joining versions. found confirms a receipt exists, while
        complete only marks the end of its serialized response, never a new write.
        Managed discussions must use their scoped context tools instead.
        """
        if routing.is_managed():
            raise _capability_error('discussion_query_forbidden',
                '此普通业务续读入口不适用于受管讨论；请使用当前事项的 read_context_item 或 read_material。')
        try:
            registered=False
            if name not in PAGE_QUERIES:
                if name in get_args(QueryName):
                    raise _capability_error('business_page_query','状态、设置和能力目录使用各自的读取入口。')
                registered=any(entry.get('kind')=='query' and entry.get('name')==name
                               for entry in raw_capabilities()['code_extensions'])
                if not registered:raise _capability_error('unknown_query','Query is not registered.')
            validate_page_request(name, params, offset, version,registered=registered)
            value = client.query(name, **params)
            return business_page(name, params, value, offset=offset, version=version, byte_limit=byte_limit,registered=registered)
        except Exception as exc:
            if hasattr(exc, 'code'):
                raise ToolError(json.dumps({'code': exc.code, 'message': str(exc),
                    'details': getattr(exc, 'details', {})}, ensure_ascii=False)) from exc
            raise

    @server.tool(annotations=READ, structured_output=True)
    def list_entities(type: str | None = None, parent_id: str | None = None, search: str | None = None,
                      status: str | None = None, archived: bool = False,
                      limit: int = 100, offset: int = 0, term_scope: str | None = None) -> dict[str, Any]:
        """Find current objects by type, parent, status or text, with bounded paging."""
        values = {"type": type, "parent_id": parent_id, "search": search, "status": status,
                  "archived": archived, "limit": limit, "offset": offset, "term_scope":term_scope}
        return query("list", **{k: v for k, v in values.items() if v is not None})

    @server.tool(annotations=READ, structured_output=True)
    def get_entity(id: str, links_offset: int = 0, links_limit: int = 500, links_revision: int | None = None) -> dict[str, Any]:
        """Read an object, its version, children, relationships and bounded history.
        For a business-query-json/1 response, follow continuation and concatenate
        all json_fragment values before parsing the complete original view."""
        return query("get", id=id, **({"links_offset":links_offset} if links_offset else {}), **({"links_limit":links_limit} if links_limit!=500 else {}), **({"links_revision":links_revision} if links_revision is not None else {}))

    @server.tool(annotations=READ, structured_output=True)
    def planning_context(date: str, mode: Literal["standard", "low_state", "no_precise_time", "rest"] = "standard") -> dict[str, Any]:
        """Read tasks, hard events, rules, capacity and unknowns before proposing a plan.

        Missing capacity is unknown. Preserve hard constraints even when candidate
        tasks are paginated; do not treat incomplete task coverage as exhaustive.
        """
        return query("prepare_context", goal="生成每日计划", scope={"kind":"daily_plan","date":date})

    @server.tool(annotations=READ, structured_output=True)
    def review_period(start: str, end: str) -> dict[str, Any]:
        """Read evidence-based metrics and unknown coverage for an ISO date interval."""
        return query("review", start=start, end=end)

    @server.tool(annotations=READ, structured_output=True)
    def recover_receipt(request_id: str) -> dict[str, Any]:
        """Recover a committed result after timeout or in another conversation.
        A large receipt retains found/request_id/receipt_metadata; follow its
        continuation to reconstruct the full receipt. Never repeat the write
        merely because the result requires more than one fragment."""
        return query("receipt", request_id=request_id)

    @server.tool(annotations=WRITE, structured_output=True)
    def create_entity(type: str, title: str, request_id: str, epoch: str, expected_revision: int,
                      parent_id: str | None = None, status: str | None = None,
                      data: dict[str, Any] | None = None) -> dict[str, Any]:
        """Create one task/project/domain/course/event/note or registered extension type.

        Discover legal type fields with capabilities first. A primary parent is
        ownership, not a cross-reference. Use the same request_id only on retry.
        """
        payload: dict[str, Any] = {"type": type, "title": title, "data": data or {}}
        if parent_id is not None:
            payload["parent_id"] = parent_id
        if status is not None:
            payload["status"] = status
        return command("create", payload, request_id, epoch, expected_revision)

    @server.tool(annotations=WRITE, structured_output=True)
    def update_entity(id: str, version: int, patch: dict[str, Any], request_id: str,
                      epoch: str, expected_revision: int) -> dict[str, Any]:
        """Update explicitly requested fields; use exact entity version from get_entity.

        Changes are optimistic, so another conversation or GUI edit cannot be
        silently overwritten. Use move/archive commands for parent/archive changes.
        """
        return command("update", {"id": id, "version": version, "patch": patch}, request_id, epoch, expected_revision)

    @server.tool(annotations=WRITE, structured_output=True)
    def record_feedback(target_id: str, business_date: str, dimensions: FeedbackDimensions,
                        source_text: str, request_id: str, epoch: str, expected_revision: int) -> dict[str, Any]:
        """Record only explicitly reported dimensions; unspecified values remain unknown.

        Actual minutes do not imply completion. Submission does not imply mastery.
        Preserve the original business date for replies after midnight. This does
        not automatically complete the task or rewrite the global plan.
        """
        payload = {"target_id": target_id, "business_date": business_date,
                   "dimensions": dimensions.model_dump(exclude_none=True), "source_text": source_text}
        return command("record_feedback", payload, request_id, epoch, expected_revision)

    @server.tool(annotations=WRITE, structured_output=True)
    def save_plan(date: str, mode: Literal["standard", "low_state", "no_precise_time", "rest"],
                  blocks: list[PlanBlock], request_id: str, epoch: str, expected_revision: int,
                  title: str | None = None, source_text: str = "") -> dict[str, Any]:
        """Save a plan after reading planning_context; deterministic rules validate it.

        Planned blocks never record actual performance. Hard events/rules changed
        since the context was read cause a conflict instead of a blind overwrite.
        """
        payload = {"date": date, "mode": mode, "blocks": [x.model_dump(exclude_none=True) for x in blocks], "source_text": source_text}
        if title:
            payload["title"] = title
        return command("create_plan", payload, request_id, epoch, expected_revision)

    @server.tool(annotations=WRITE, structured_output=True)
    def create_checkin(date: str, request_id: str, epoch: str, expected_revision: int,
                       target_ids: list[str] | None = None) -> dict[str, Any]:
        """Create a durable dated question set, shared with GUI and new conversations."""
        payload: dict[str, Any] = {"date": date}
        if target_ids is not None:
            payload["target_ids"] = target_ids
        return command("create_checkin", payload, request_id, epoch, expected_revision)

    @server.tool(annotations=WRITE, structured_output=True)
    def respond_checkin(id: str, answers: list[CheckinAnswer], source_text: str,
                         request_id: str, epoch: str, expected_revision: int) -> dict[str, Any]:
        """Answer exact stored questions. Silence/unanswered questions create no facts."""
        return command("respond_checkin", {"id": id, "answers": [a.model_dump(exclude_none=True) for a in answers], "source_text": source_text}, request_id, epoch, expected_revision)

    @server.tool(annotations=WRITE, structured_output=True)
    def save_review(start: str, end: str, text: str, request_id: str, epoch: str,
                    expected_revision: int, title: str | None = None) -> dict[str, Any]:
        """Save a review and its current metrics snapshot; unknown coverage stays unknown."""
        payload = {"start": start, "end": end, "text": text}
        if title:
            payload["title"] = title
        return command("save_review", payload, request_id, epoch, expected_revision)

    @server.tool(annotations=WRITE, structured_output=True)
    def refile_source(id: str, version: int, library_subdir: str, request_id: str,
                      epoch: str, expected_revision: int) -> dict[str, Any]:
        """Move an existing original within its owner's archive folder.

        Read library_destinations(id) first for the current version and choices.
        library_subdir is owner-relative, using / between directory names; an
        explicit empty string selects the owner folder root. Never pass absolute
        paths or parent traversal. The receipt's result.library is the actual
        location; archive_cleanup reports whether the prior copy was removed or
        retained. Keep the same request_id and payload after an uncertain result.
        This ordinary write is unavailable in a managed discussion; use the
        management app's file controls there, never bypass candidate boundaries.
        """
        return command('refile_source',{'id':id,'version':version,'library_subdir':library_subdir},
                       request_id,epoch,expected_revision)

    @server.tool(annotations=WRITE, structured_output=True)
    def execute_command(name: str, payload: dict[str, Any], request_id: str,
                        epoch: str, expected_revision: int) -> dict[str, Any]:
        """Execute a named business command advertised by capabilities, never SQL/scripts.

        Use specific tools for common workflows. Use this for move/archive/links,
        registered extension operations, assets, backup, scheduler and job control.
        A create_job with kind=ai explicitly starts background reasoning;
        ordinary operations never do. Configuration/restore actions require the
        user's specific intent. A proposal must be reviewed before apply_proposal.
        Unavailable commands return a typed error, not a fabricated success.
        For add_source/import_asset, read library_destinations(owner_id) first.
        Set payload.library_subdir to the chosen owner-relative folder, using /;
        an explicit empty string selects the root. Do not guess a category from
        a filename. Existing classifications require an explicit destination.
        library_location_conflict means identical content is already elsewhere:
        read its current id/version, then use refile_source when authorized.
        Report result.library.path as the actual archive location, not an intended
        path or a web open_resource text-preview path. A registration receipt
        alone does not prove categorization or complete source reading.
        """
        routing.guard_write()
        capabilities = raw_capabilities()
        if name not in capabilities["commands"]:
            raise ToolError(json.dumps({"code": "unknown_command", "message": "Command is not registered."}))
        return command(name, payload, request_id, epoch, expected_revision)

    def begin_discussion(text: str, request_id: str) -> dict[str, Any]:
        """Begin this exact user turn in the software matter bound to this Codex
        call. Identity comes from transport metadata, never a tool argument.
        Reuses a pending software request or starts a request in the same matter;
        never starts another model. Reuse request_id only for identical retries.
        Returns fresh context, job_id, generation and allowed candidate commands."""
        return routing.request('begin', text=text, request_id=request_id)

    def submit_candidate(job_id: str, generation: int, proposal: dict[str, Any]) -> dict[str, Any]:
        """Return a candidate for the current bound matter using begin_discussion's
        job handle. proposal contains summary, unknowns, sources and actions.
        Each action has command, reason and payload_json. Saves for review only;
        actual changes require the user's confirmation in the management app."""
        return routing.request('submit', job_id=job_id, generation=generation, proposal=proposal)

    if client_profile == 'codex':
        server.tool(annotations=WRITE, structured_output=True)(begin_discussion)
        server.tool(annotations=WRITE, structured_output=True)(submit_candidate)

    from .context_mcp import register_tools
    register_tools(server,query)
    return server


def run(data_dir: str | Path, *, client_profile: str = 'codex', full_catalog: bool = False) -> None:
    create_server(data_dir, client_profile=client_profile, full_catalog=full_catalog).run(transport="stdio")


def main() -> None:
    parser = argparse.ArgumentParser(description=APP_NAME + " MCP 接口（标准输入输出）")
    parser.add_argument("--data-dir", required=True, help="与桌面客户端相同的正式数据目录")
    args = parser.parse_args()
    run(args.data_dir)


if __name__ == "__main__":
    main()
