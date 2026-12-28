from floraplan.models import AuditLog
from floraplan.services.audit_anchor import capture, verify


def test_audit_prefix_anchor_append_tamper_delete(session):
    row=AuditLog(user_login="private-user-marker",action="test",details="private-payload-marker")
    session.add(row)
    session.commit()
    anchor=capture(session)
    assert "private" not in repr(anchor) and verify(session,anchor)
    session.add(AuditLog(action="later"))
    session.commit()
    assert verify(session,anchor)
    row.details="changed"
    session.commit()
    assert not verify(session,anchor)
    row.details="private-payload-marker"
    session.commit()
    assert verify(session,anchor)
    session.delete(row)
    session.commit()
    assert not verify(session,anchor)


def test_audit_anchor_rejects_malformed_without_raw_output(session):
    assert not verify(session,{"format":"untrusted","digest":"private-marker"})
    anchor=capture(session)
    assert not verify(session,{**anchor,"count":True})
    assert not verify(session,{**anchor,"digest":"bad"})
