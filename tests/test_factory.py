"""Factory enterprise integration tests using a temporary isolated SQLite database."""
import uuid
from fastapi.testclient import TestClient
from app.main import app
from app.services import factory_store as store


def test_factory_isolation_and_delivery(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DB_PATH", tmp_path / "factory.sqlite")
    monkeypatch.setenv("FACTORY_SESSION_SECRET", "sample-session-secret-just-for-tests")
    monkeypatch.setenv("FACTORY_ADMIN_TOKEN", "bootstrap-token")
    c=TestClient(app)
    def provision(tenant,name,role="employee"):
        r=c.post("/api/factory/bootstrap/employees",
          headers={"Authorization":"Bearer bootstrap-token"},
          json={"tenant":tenant,"username":name,"display_name":name,"password":"strong-password-123","role":role})
        assert r.status_code==201,r.text
        login=c.post("/api/factory/auth/login",json={"tenant":tenant,"username":name,"password":"strong-password-123"})
        assert login.status_code==200,login.text
        return r.json()["id"],{"Authorization":"Bearer "+login.json()["access_token"]}
    alice,a=provision("egypt","alice")
    bob,b=provision("egypt","bob")
    outsider,o=provision("other","outsider")
    unauthorized=c.get("/api/factory/employees")
    assert unauthorized.status_code==401
    assert len(c.get("/api/factory/employees",headers=o).json()["employees"])==1
    assert c.post("/api/factory/conversations",headers=a,json={"recipient_id":outsider}).status_code==422
    created=c.post("/api/factory/conversations",headers=a,json={"recipient_id":bob})
    assert created.status_code==201,created.text
    cid=created.json()["conversation_id"]
    duplicate=c.post("/api/factory/conversations",headers=b,json={"recipient_id":alice})
    assert duplicate.json()["conversation_id"]==cid
    msg_id=str(uuid.uuid4())
    original=store.create_message(store.verify_session(a["Authorization"][7:]),cid,msg_id,
                                  "zh-CN","ar-EG","检查100件上衣")
    repeated=store.create_message(store.verify_session(a["Authorization"][7:]),cid,msg_id,
                                  "zh-CN","ar-EG","检查100件上衣")
    assert original["id"]==repeated["id"]
    assert original["sequence_no"]==1
    assert c.get("/api/factory/conversations/"+cid+"/messages",headers=o).status_code==403
    assert c.post("/api/factory/messages/"+msg_id+"/ack",headers=a).status_code==403
    assert c.post("/api/factory/messages/"+msg_id+"/ack",headers=b).status_code==200
    assert c.post("/api/factory/messages/"+msg_id+"/ack",headers=b).json()["status"]=="delivered"
    assert c.post("/api/factory/messages/"+msg_id+"/feedback",headers=b,
      json={"category":"translation","suggestion":"This should be retranslated"}).status_code==201
    assert c.get("/api/factory/feedback",headers=b).status_code==403
    assert c.get("/api/factory/feedback",headers=o).status_code==403
    assert len(c.get("/api/factory/conversations/"+cid+"/messages",headers=a).json()["messages"])==1


def test_terminology_review(tmp_path,monkeypatch):
    monkeypatch.setattr(store,"DB_PATH",tmp_path/"factory.sqlite")
    monkeypatch.setenv("FACTORY_SESSION_SECRET","another-long-test-session-secret")
    user=store.create_employee("factory","reviewer","Reviewer","very-long-password","reviewer")
    with store.connect() as db:row=db.execute("SELECT * FROM employees WHERE id=?",(user,)).fetchone()
    headers={"Authorization":"Bearer "+store.issue_session(row)}
    client=TestClient(app)
    term=client.post("/api/factory/terminology",headers=headers,json={
      "source_term":"袖口","target_language":"ar-EG","translation":"Arabic term approved by local reviewer",
      "meaning":"Garment cuff","process":"sewing"
    })
    assert term.status_code==201,term.text
    term_id=term.json()["id"]
    reviewed=client.post("/api/factory/terminology/"+term_id+"/review",headers=headers,json={"status":"published"})
    assert reviewed.status_code==200,reviewed.text
    data=client.get("/api/factory/terminology",headers=headers).json()
    assert data["terms"][0]["status"]=="published"
    assert data["terms"][0]["version"]==2
