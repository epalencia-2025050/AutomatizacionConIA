import json
from unittest.mock import Mock
import pytest
from src.agent import gemini
from src.agent.matching import semantic


def test_model_list(monkeypatch):
    call = Mock(return_value={"models": [
        {"name":"models/gemini-test", "supportedGenerationMethods":["generateContent"]},
        {"name":"models/gemini-other", "supportedGenerationMethods":["embedContent"]}]})
    monkeypatch.setattr(gemini, "request", call)
    assert gemini.models("test") == ["gemini-test"]


@pytest.mark.parametrize("index,score,expected", [(0,.99,True),(-1,1,False),(0,.5,False)])
def test_match(monkeypatch, index, score, expected):
    c = Mock(model="gemini-test", confidence=.96)
    c.secret.return_value = "private-test"
    conn = Mock()
    monkeypatch.setattr(gemini,"HTTPSConnection",Mock(return_value=conn))
    response = conn.getresponse.return_value
    response.status = 200
    response.read.return_value = json.dumps({"candidates":[{"finishReason":"STOP","content":{"parts":[
        {"text":json.dumps(dict(index=index,confidence=score))}]}}]})
    product = dict(name="Cable",category="Accesorios",vendor="excluded")
    assert (semantic(c,"Cable",[product]) is product) == expected
    c.secret.assert_called_once_with("GEMINI")
    _, path, body, headers = conn.request.call_args.args
    assert "private-test" not in path and b"private-test" not in body and b"excluded" not in body
    assert headers["x-goog-api-key"] == "private-test"


def test_invalid_answer(monkeypatch):
    monkeypatch.setattr(gemini, "request", Mock(return_value={"candidates":[
        {"finishReason":"STOP","content":{"parts":[{"text":'{"index":8,"confidence":1}'}]}}]}))
    with pytest.raises(ValueError):
        gemini.classify("test", "gemini-test", "texto", [])
