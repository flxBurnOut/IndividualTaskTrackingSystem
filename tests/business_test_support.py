"""Submit synthetic commands against the recorded business epoch and revision."""
import uuid


def command_receipt(core, name, payload, *, request_id=None, state=None):
    state = state or core.query('state')
    return core.command(name, payload, request_id=request_id or str(uuid.uuid4()), epoch=state['epoch'], expected_revision=state['revision'])


def command_result(core, name, payload):
    return command_receipt(core, name, payload)['result']
