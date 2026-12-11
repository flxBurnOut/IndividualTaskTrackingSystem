import pytest
from management.discussion_mcp import _normal_text


@pytest.mark.parametrize('text', ['[SC3060] Tutorial 6 已整理，等待核对。', '[待确认] 下次 Lecture 的编号还需核对。', '[IE0005] Quiz 2：待确认提交情况。'])
def test_course_and_status_labels_are_readable_messages_not_json(text):
    assert _normal_text(text)==text
    assert _normal_text('{"actions":[]}')==''
