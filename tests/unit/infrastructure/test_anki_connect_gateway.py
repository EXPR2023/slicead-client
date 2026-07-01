import json

from slicead.infrastructure.anki_connect_gateway import AnkiConnectGateway


class _DummyResponse:
    def __init__(self, payload):
        self._raw = payload if isinstance(payload, bytes) else json.dumps(payload, ensure_ascii=False).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        _ = exc_type
        _ = exc
        _ = tb
        return False

    def read(self):
        return self._raw


def test_fetch_review_snapshot_returns_summary(monkeypatch):
    gateway = AnkiConnectGateway()

    def _fake_urlopen(req, timeout):
        _ = timeout
        payload = json.loads(req.data.decode("utf-8"))
        action = payload.get("action")
        mapping = {
            "deckNames": ["Default", "Math"],
            "getNumCardsReviewedToday": 9,
            "getNumCardsTotal": 320,
        }
        return _DummyResponse({"result": mapping[action], "error": None})

    monkeypatch.setattr("slicead.infrastructure.anki_connect_gateway.request.urlopen", _fake_urlopen)

    snapshot = gateway.fetch_review_snapshot(max_items=20)

    assert snapshot["ok"] is True
    assert snapshot["source"] == "anki_connect"
    assert snapshot["summary"]["deck_count"] == 2
    assert snapshot["summary"]["reviewed_today"] == 9
    assert snapshot["summary"]["total_cards"] == 320


def test_fetch_review_snapshot_returns_error_payload_when_remote_error(monkeypatch):
    gateway = AnkiConnectGateway()

    def _fake_urlopen(_req, timeout):
        _ = timeout
        return _DummyResponse({"result": None, "error": "anki not running"})

    monkeypatch.setattr("slicead.infrastructure.anki_connect_gateway.request.urlopen", _fake_urlopen)

    snapshot = gateway.fetch_review_snapshot()
    assert snapshot["ok"] is False
    assert "anki not running" in snapshot["message"]


def test_add_notes_returns_error_payload_on_timeout(monkeypatch):
    gateway = AnkiConnectGateway(timeout_seconds=0.01)
    seen_timeout = {}

    def _fake_urlopen(_req, timeout):
        seen_timeout["value"] = timeout
        raise TimeoutError("timed out")

    monkeypatch.setattr("slicead.infrastructure.anki_connect_gateway.request.urlopen", _fake_urlopen)

    result = gateway.add_notes([{"deckName": "Default", "modelName": "Basic", "fields": {"Front": "Q", "Back": "A"}}])

    assert result["ok"] is False
    assert result["note_ids"] == []
    assert "addNotes" in result["message"]
    assert "超时" in result["message"]
    assert seen_timeout["value"] >= 15.0


def test_fetch_review_snapshot_preflights_local_connection_refused_without_urlopen(monkeypatch):
    gateway = AnkiConnectGateway(base_url="http://127.0.0.1:8765")
    monkeypatch.setattr(gateway, "_should_preflight_connection", lambda: True)
    monkeypatch.setattr(gateway, "_tcp_connect_ex", lambda _family, _address, _timeout: 10061)
    monkeypatch.setattr(
        "slicead.infrastructure.anki_connect_gateway.request.urlopen",
        lambda _req, timeout: (_ for _ in ()).throw(AssertionError("urlopen should not be called")),
    )

    snapshot = gateway.fetch_review_snapshot()

    assert snapshot["ok"] is False
    assert "连接被拒绝" in snapshot["message"]
    assert "8765" in snapshot["message"]


def test_fetch_review_snapshot_tolerates_unsupported_optional_actions(monkeypatch):
    gateway = AnkiConnectGateway()

    def _fake_urlopen(req, timeout):
        _ = timeout
        payload = json.loads(req.data.decode("utf-8"))
        action = payload.get("action")
        if action == "deckNames":
            return _DummyResponse({"result": ["Default"], "error": None})
        if action in {"getNumCardsReviewedToday", "getNumCardsTotal"}:
            return _DummyResponse({"result": None, "error": "unsupported action"})
        return _DummyResponse({"result": None, "error": None})

    monkeypatch.setattr("slicead.infrastructure.anki_connect_gateway.request.urlopen", _fake_urlopen)

    snapshot = gateway.fetch_review_snapshot(max_items=20)

    assert snapshot["ok"] is True
    assert snapshot["summary"]["deck_count"] == 1
    assert snapshot["summary"]["reviewed_today"] == 0
    assert snapshot["summary"]["total_cards"] == -1


def test_create_deck_calls_ankiconnect_create_deck(monkeypatch):
    gateway = AnkiConnectGateway()
    called_actions = []

    def _fake_urlopen(req, timeout):
        _ = timeout
        payload = json.loads(req.data.decode("utf-8"))
        called_actions.append((payload.get("action"), payload.get("params", {})))
        return _DummyResponse({"result": None, "error": None})

    monkeypatch.setattr("slicead.infrastructure.anki_connect_gateway.request.urlopen", _fake_urlopen)

    result = gateway.create_deck("Biology")

    assert result["ok"] is True
    assert called_actions == [("createDeck", {"deck": "Biology"})]


def test_move_cards_validates_input(monkeypatch):
    gateway = AnkiConnectGateway()

    invalid_result = gateway.move_cards([], "Default")
    assert invalid_result["ok"] is False
    assert "缺少可移动的 card_ids" in invalid_result["message"]

    called_actions = []

    def _fake_urlopen(req, timeout):
        _ = timeout
        payload = json.loads(req.data.decode("utf-8"))
        called_actions.append((payload.get("action"), payload.get("params", {})))
        return _DummyResponse({"result": None, "error": None})

    monkeypatch.setattr("slicead.infrastructure.anki_connect_gateway.request.urlopen", _fake_urlopen)

    result = gateway.move_cards([1001, 1002, -1], "Default")

    assert result["ok"] is True
    assert called_actions == [("changeDeck", {"cards": [1001, 1002], "deck": "Default"})]


def test_delete_decks_and_notes_actions(monkeypatch):
    gateway = AnkiConnectGateway()
    called_actions = []

    def _fake_urlopen(req, timeout):
        _ = timeout
        payload = json.loads(req.data.decode("utf-8"))
        action = payload.get("action")
        params = payload.get("params", {})
        called_actions.append((action, params))
        if action == "cardsToNotes":
            return _DummyResponse({"result": [301, 302, 302], "error": None})
        return _DummyResponse({"result": None, "error": None})

    monkeypatch.setattr("slicead.infrastructure.anki_connect_gateway.request.urlopen", _fake_urlopen)

    deck_result = gateway.delete_decks(["Deck A", "Deck A", "Deck B"], cards_too=True)
    note_result = gateway.delete_notes([301, 302, -1, 302])
    note_ids = gateway.cards_to_notes([201, 202, 202])

    assert deck_result["ok"] is True
    assert deck_result["deleted_count"] == 2
    assert note_result["ok"] is True
    assert note_result["deleted_count"] == 2
    assert note_ids == [301, 302]
    assert called_actions == [
        ("deleteDecks", {"decks": ["Deck A", "Deck B"], "cardsToo": True}),
        ("deleteNotes", {"notes": [301, 302]}),
        ("cardsToNotes", {"cards": [201, 202]}),
    ]


def test_add_notes_and_info_actions(monkeypatch):
    gateway = AnkiConnectGateway()
    called_actions = []

    def _fake_urlopen(req, timeout):
        _ = timeout
        payload = json.loads(req.data.decode("utf-8"))
        action = payload.get("action")
        called_actions.append((action, payload.get("params", {})))
        if action == "modelNames":
            return _DummyResponse({"result": ["Basic"], "error": None})
        if action == "addNotes":
            return _DummyResponse({"result": [101, 102], "error": None})
        if action == "findNotes":
            return _DummyResponse({"result": [101], "error": None})
        if action == "findCards":
            return _DummyResponse({"result": [201, 202], "error": None})
        if action == "notesInfo":
            return _DummyResponse({"result": [{"noteId": 101, "cards": [201]}], "error": None})
        if action == "cardsInfo":
            return _DummyResponse({"result": [{"cardId": 201}], "error": None})
        if action == "getDeckStats":
            return _DummyResponse({"result": {"1": {"name": "Default", "total_in_deck": 2}}, "error": None})
        if action == "guiBrowse":
            return _DummyResponse({"result": [101], "error": None})
        return _DummyResponse({"result": None, "error": None})

    monkeypatch.setattr("slicead.infrastructure.anki_connect_gateway.request.urlopen", _fake_urlopen)

    assert gateway.model_names() == ["Basic"]
    add_result = gateway.add_notes([{"deckName": "Default", "modelName": "Basic", "fields": {"Front": "Q", "Back": "A"}}])
    assert add_result["ok"] is True
    assert add_result["note_ids"] == [101, 102]
    assert gateway.find_notes("tag:slicead") == [101]
    assert gateway.find_cards("deck:Default") == [201, 202]
    assert gateway.notes_info([101]) == [{"noteId": 101, "cards": [201]}]
    assert gateway.cards_info([201]) == [{"cardId": 201}]
    assert gateway.deck_stats(["Default"]) == {"1": {"name": "Default", "total_in_deck": 2}}
    assert gateway.open_browser("tag:slicead")["ok"] is True

    assert [item[0] for item in called_actions] == [
        "modelNames",
        "addNotes",
        "findNotes",
        "findCards",
        "notesInfo",
        "cardsInfo",
        "getDeckStats",
        "guiBrowse",
    ]


def test_model_field_names_add_field_and_create_model_actions(monkeypatch):
    gateway = AnkiConnectGateway()
    called_actions = []

    def _fake_urlopen(req, timeout):
        _ = timeout
        payload = json.loads(req.data.decode("utf-8"))
        action = payload.get("action")
        called_actions.append((action, payload.get("params", {})))
        if action == "modelFieldNames":
            return _DummyResponse({"result": ["Front", "Back"], "error": None})
        if action == "modelFieldAdd":
            return _DummyResponse({"result": None, "error": None})
        if action == "createModel":
            return _DummyResponse({"result": {"id": 42}, "error": None})
        return _DummyResponse({"result": None, "error": None})

    monkeypatch.setattr("slicead.infrastructure.anki_connect_gateway.request.urlopen", _fake_urlopen)

    assert gateway.model_field_names("Basic") == ["Front", "Back"]
    add_field_result = gateway.add_model_field("Basic", "Source", index=2)
    result = gateway.create_model(
        "Slicead Basic",
        ["Front", "Back"],
        [{"Name": "Card 1", "Front": "{{Front}}", "Back": "{{Back}}"}],
        css=".card {}",
    )

    assert add_field_result["ok"] is True
    assert result["ok"] is True
    assert called_actions == [
        ("modelFieldNames", {"modelName": "Basic"}),
        ("modelFieldAdd", {"modelName": "Basic", "fieldName": "Source", "index": 2}),
        (
            "createModel",
            {
                "modelName": "Slicead Basic",
                "inOrderFields": ["Front", "Back"],
                "css": ".card {}",
                "cardTemplates": [{"Name": "Card 1", "Front": "{{Front}}", "Back": "{{Back}}"}],
            },
        ),
    ]
