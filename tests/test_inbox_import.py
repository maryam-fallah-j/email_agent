"""Offline checks for the explicit Inbox import."""

from types import SimpleNamespace
from unittest.mock import Mock

from scripts.inbox_import import import_inbox


def test_imports_all_pages_and_senders_without_inbox_actions():
    nylas = Mock()
    nylas.folders.list.return_value.data = [SimpleNamespace(name="INBOX", id="inbox-id")]
    first = SimpleNamespace(id="one", from_=[SimpleNamespace(email="a@example.com", name=None)],
                            subject="Fictional meeting", body="Meet on Tuesday", snippet=None)
    second = SimpleNamespace(id="two", from_=[SimpleNamespace(email="b@example.com", name=None)],
                             subject="Fictional task", body="Send the report", snippet=None)
    nylas.messages.list.side_effect = [
        SimpleNamespace(data=[first], next_cursor="page-2"),
        SimpleNamespace(data=[second], next_cursor=None),
    ]
    repository = Mock()
    repository.save.side_effect = ["key-one", "key-two"]
    embeddings = Mock()

    result = import_inbox(nylas, repository, embeddings, "fake-grant")

    assert result == {"seen": 2, "indexed": 2, "skipped": 0, "failed": 0}
    assert nylas.messages.list.call_args_list[0].kwargs["query_params"] == {"in": "inbox-id", "limit": 200}
    assert nylas.messages.list.call_args_list[1].kwargs["query_params"]["page_token"] == "page-2"
    assert [call.args[0].data.object.senders[0].email for call in repository.save.call_args_list] == [
        "a@example.com", "b@example.com",
    ]
    assert repository.embed_pending.call_count == 2
