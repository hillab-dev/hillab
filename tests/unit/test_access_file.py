"""The access file: grants, suspensions and who can't be locked out (decision 0043)."""

from __future__ import annotations

import threading

import pytest
from pydantic import ValidationError

from hillab.service.auth.access import (
    AccessData,
    AccessError,
    AccessFile,
    Grant,
    Suspension,
    put_grant,
    take_grant,
)

ME = {"by": "local", "by_id": "local:me"}


def grant(subject="github:alice", role="viewer", project="fw", **kw):
    return Grant(subject=subject, role=role, project=project, **ME, **kw)


def admin(subject="github:id/1"):
    return Grant(subject=subject, role="admin", **ME)


def test_a_new_role_replaces_the_one_there(tmp_path):
    f = AccessFile.at(tmp_path)
    with f.change(config_admins=True) as d:
        put_grant(d, grant())
        put_grant(d, grant(project="boot"))
    with f.change(config_admins=True) as d:
        old = put_grant(d, grant("github:Alice", "maintainer"))
    assert old is not None and old.role == "viewer"
    assert {(g.project, g.role) for g in f.read().grants} == {
        ("fw", "maintainer"),
        ("boot", "viewer"),
    }


def test_ids_that_differ_only_in_case_are_two_people(tmp_path):
    f = AccessFile.at(tmp_path)
    with f.change(config_admins=True) as d:
        put_grant(d, grant("corp:id/aB"))
        assert put_grant(d, grant("corp:id/Ab")) is None
    assert len(f.read().grants) == 2


def test_nothing_is_written_when_the_block_raises(tmp_path):
    f = AccessFile.at(tmp_path)
    with pytest.raises(RuntimeError), f.change(config_admins=True) as d:
        put_grant(d, grant())
        raise RuntimeError("the audit log is down")
    assert f.read().grants == [] and not f.path.exists()


def test_the_last_admin_stays_unless_config_has_one(tmp_path):
    f = AccessFile.at(tmp_path)
    with f.change(config_admins=False) as d:
        put_grant(d, admin())
        put_grant(d, admin("github:@acme/ops"))  # a team may be empty: it doesn't count
    gid = f.read().grants[0].id
    with pytest.raises(AccessError) as e, f.change(config_admins=False) as d:
        take_grant(d, gid)
    assert e.value.code == "last_admin"
    with pytest.raises(AccessError), f.change(config_admins=False) as d:
        d.suspended.append(Suspension(person_id="github:id/1", label="github:alice", **ME))
    assert len(f.read().grants) == 2 and f.read().suspended == []
    with f.change(config_admins=True) as d:
        take_grant(d, gid)
    assert len(f.read().grants) == 1


@pytest.mark.parametrize(
    "bad",
    [
        {"role": "viewer", "project": None},
        {"role": "admin"},
        {"role": "lab-admin"},
        {"role": "developer", "subject": "*"},
    ],
)
def test_a_role_names_the_right_kind_of_place(bad):
    with pytest.raises(ValidationError):
        grant(**bad)


def test_writers_take_turns(tmp_path):
    def add(n: int) -> None:
        with AccessFile.at(tmp_path).change(config_admins=True) as d:
            put_grant(d, grant(f"github:p{n}"))

    ts = [threading.Thread(target=add, args=(n,)) for n in range(20)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert len(AccessFile.at(tmp_path).read().grants) == 20


def test_an_admin_granted_by_login_and_suspended_by_id_is_no_admin(tmp_path):
    f = AccessFile.at(tmp_path)
    with f.change(config_admins=False) as d:
        put_grant(d, admin("github:alice"))
    with pytest.raises(AccessError), f.change(config_admins=False) as d:
        d.suspended.append(Suspension(person_id="github:id/1", label="github:Alice", **ME))


def test_a_damaged_file_raises(tmp_path):
    f = AccessFile.at(tmp_path)
    f.path.parent.mkdir()
    f.path.write_text("{")
    with pytest.raises(ValidationError):
        f.read()


def test_an_export_keeps_two_ids_apart_that_differ_in_case():
    from hillab.service.auth.transfer import _by_key

    d = AccessData(grants=[grant("corp:id/aB"), grant("corp:id/Ab")])
    assert len(_by_key(d)) == 2
