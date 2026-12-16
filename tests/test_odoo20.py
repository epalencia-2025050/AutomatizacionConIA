import json
from unittest.mock import Mock
import pytest
from src.agent import odoo, web
from src.agent.company import Company


@pytest.fixture
def connection(monkeypatch):
    company=Company(code="A",nit="12345678",url="https://example.invalid",database="example")
    common=Mock()
    common.version.return_value={"server_version_info":[20,0,0,"final",0,"e"]}
    monkeypatch.setattr(odoo.rpc,"ServerProxy",lambda *a,**k:common)
    conn=Mock()
    monkeypatch.setattr(odoo,"HTTPSConnection",lambda *a,**k:conn)
    conn.getresponse.return_value.status=200
    conn.getresponse.return_value.read.return_value=json.dumps([{"id":7,"vat":"GT12345678"}])
    return company,conn


def test_discover_and_read_without_email(connection):
    c,conn=connection
    gateway=odoo.Odoo(c,discover=True,key="synthetic")
    assert gateway.cid==7
    gateway.rows("product.product",[],["name"],1)
    calls=conn.request.call_args_list
    assert [x.args[1] for x in calls]==["/json/2/res.company/search_read"]*2+["/json/2/product.product/search_read"]
    assert json.loads(calls[-1].args[2])["context"]["allowed_company_ids"]==[7]
    assert calls[-1].args[3]["Authorization"]=="Bearer synthetic"
    assert calls[-1].args[3]["X-Odoo-Database"]=="example"
    with pytest.raises(PermissionError):
        gateway.call("account.move","create",[{}])


def test_invalid_key_not_saved(connection,monkeypatch):
    c,conn=connection
    conn.getresponse.return_value.status=401
    monkeypatch.setenv("FEL_SERVER","1")
    writer=Mock()
    monkeypatch.setattr("src.agent.runtime.put_secret",writer)
    result=web.configure(c,{"action":"odoo","ODOO_KEY":"synthetic"})
    assert "rechazó" in result["error"]
    writer.assert_not_called()


def test_only_draft(connection):
    c,conn=connection
    api=odoo.Json2(c,"synthetic")
    with pytest.raises(PermissionError):
        api.request("account.move","create",[{"state":"posted"}],{})
    conn.request.assert_not_called()
    conn.getresponse.return_value.read.return_value="[9]"
    assert api.request("account.move","create",[{"state":"draft","move_type":"in_invoice"}],{})==9
