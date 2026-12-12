"""Pins the SDK to the platform's curated /api/v1 surface.

The platform allowlists routes server-side; anything else 404s. That check lives
there, but a client that calls a route the server does not expose fails at
runtime in a user's hands rather than here. This asserts every request the SDK
can issue lands on an allowlisted route.

Keep ALLOWED in step with the v1 route table in the platform repo.
It mirrors that table in full, including the routes this SDK does not call —
those are named in UNIMPLEMENTED, which is what keeps the distance between the
two visible rather than letting it grow quietly. The tables themselves live in
``surface_tables.py`` so the drift-check script can import them without pytest.

A mirror nobody compares is a comment. `scripts/check_surface.py` does the
comparison whenever the platform repo happens to be checked out, and its absence
is how three routes — background exec and the snapshot holdings — landed
upstream and stayed invisible here: the two tests below both stayed green,
because "every call lands on an allowlisted route" is trivially true of a
mirror that never learned the route exists. That script is run from this file,
rather than left as a command in the README, because a check somebody has to
remember is the same hole one step further back.

PARAMETERS mirrors the platform's API reference the same way, and exists because the
route table was not enough. `Range` on `GET computers/:id/files` is what lets a
file larger than one request moves come off a computer at all, and it arrived on
a route ALLOWED already listed — so every check here stayed green through a
whole feature going missing. A parameter is not a smaller kind of surface: the
call lands in the right place either way, and what is absent is the argument
that made it worth making.

Both of those compare this SDK to the platform. `surface_inventory` is the third
dimension and points inward: every public method of this SDK is named in
`exercise_everything`, not merely every route reached by one. They are different
claims wherever two methods share a route, which here is most of them — `exec`,
`open` and the guest wait are all `POST computers/:id/exec` — so a method added
beside an existing one and left out of the exercise shipped with no coverage at
all, on a suite whose whole design is that the surface is enumerable (OPL-3900).
"""

from __future__ import annotations

import io
import json
import sys
from contextlib import aclosing, closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
import respx
from tests.surface_inventory import half, inventory, names, record_named_calls
from tests.surface_tables import ALLOWED, PARAMETERS
from tests.test_account import account_report
from tests.test_artifacts import ARTIFACT_ID, artifact_manifest, download
from tests.test_retained_listings import ARTIFACT_LISTING, RESULT_LISTING
from tests.test_retained_results import EXECUTION_ID, RESULT_ID, page, result_manifest

import mandala_computer as mc

BASE = "https://api.test/api/v1"

# Routes the platform exposes that this SDK cannot yet call.
#
# ALLOWED mirrors the platform's table, so without this the two tests below
# would pass forever while the SDK fell further behind: "every call lands on an
# allowlisted route" stays true no matter how few calls there are. Pinning the
# difference makes the gap a number that has to be edited down deliberately, and
# makes a route added upstream show up here as a failing test rather than as a
# feature nobody noticed.
#: One page of ``GET account/audit``.
AUDIT_LOG_PAGE = {
    "entries": [
        {
            "id": "aud_1042",
            "time": "2026-12-08T14:03:11.204Z",
            "action": "computer.start",
            "target": "vm-3f9a1c2e",
            "result": "ok",
            "actor": {
                "type": "user",
                "id": "usr-6b1e0c4d8a2f9e73",
                "email": "dev@example.com",
                "role": "member",
                "via": "api-key",
                "key_id": "key-8c2d4e6f0a1b",
                "operator": None,
                "ip": "203.0.113.24",
            },
            "detail": None,
        }
    ],
    "next_cursor": None,
    "complete": True,
    "gaps": [],
    "retention_days": 90,
}

#: ``GET account/policy`` (and the PATCH's answer): one switch on, none locked.
ACCOUNT_POLICY = {
    "disable_agent": True,
    "disable_snapshot_schedules": False,
    "require_mfa": False,
    "locked_by_operator": [],
    "pending": {},
}

#: ``GET account/closure`` for an account an owner has asked to close.
ACCOUNT_CLOSURE = {
    "status": "scheduled",
    "requested_at": "2026-12-10T14:05:00.000Z",
    "requested_by": "owner@example.com",
    "purge_at": "2026-12-17T14:05:00.000Z",
    "cancellable": True,
}

UNIMPLEMENTED = {
    # The OpenAI-shaped door onto the agent loop, which `POST
    # computers/:id/agent` is the front of and this SDK does drive.
    #
    # Deliberately not wrapped, and not a gap waiting to be closed: a caller who
    # wants this route already has an OpenAI client and points its base_url
    # here, which is the entire reason the platform put the door there. A
    # second, worse OpenAI client inside this SDK would be a maintenance
    # obligation with no user. The TypeScript SDK leaves it out for the same
    # reason, in the same set.
    ("POST", "chat/completions"),
}

# Parameters the SDK does not yet send or deliberately omits.
#
# UNIMPLEMENTED's counterpart, and the same argument: PARAMETERS mirrors the
# platform, so without this the difference between "documented" and "sent" would
# have nowhere to be written down and no test could tell a parameter nobody got
# round to from one nobody wants.
#
# Parameters of a route in UNIMPLEMENTED are not listed, the TypeScript SDK's
# rule: a route nobody calls sends none of its parameters, and that route's own
# line already says why. Only a CALLED route's unsent parameter belongs here.
UNIMPLEMENTED_PARAMETERS = {
    # `manage_keys: true` is refused from every API key (403): the permission
    # is granted only from a dashboard session, and false is the default. There
    # is nothing for this SDK to send.
    "POST api-keys  body:manage_keys",
    # `keys: ["ctrl", "c"]` is sent instead. The chord-as-one-string form cannot
    # express a key whose own name contains the separator.
    "POST computers/:id/input  body:key",
    # `amount` is sent instead. Same value, two names.
    "POST computers/:id/input  body:scroll_amount",
    # A background run is kept so it can be read back: the platform refuses
    # `store: false` there, and `true` is its default, so there is nothing for
    # this SDK to send (OPL-6084).
    "POST computers/:id/agent/runs  body:store",
}

#: UNIMPLEMENTED in the spelling PARAMETERS is keyed by.
UNIMPLEMENTED_WHERE = {f"{method} {pattern}" for method, pattern in UNIMPLEMENTED}

#: Header names the platform documents anywhere — the ones worth looking for on
#: a recorded request. Every call also carries an Authorization and an Accept
#: this SDK wrote itself, and neither is a parameter a caller chose.
DOCUMENTED_HEADERS = {
    name.removeprefix("header:")
    for names in PARAMETERS.values()
    for name in names
    if name.startswith("header:")
}

COMPUTER = {"id": "vm-1", "name": "d", "status": "running", "os": "linux", "cpu": 1}
SNAPSHOT = {"id": "snap-1", "computer_id": "vm-1", "name": "s", "kind": "disk", "state": "durable"}
HOLDINGS = {"count": 1, "size_bytes": 2, "fingerprint": "fp-abc"}
# The schedule routes answer the whole window (OPL-5974), not the computer record.
SCHEDULE = {"enabled": True, "hour": 4, "minute": 0, "tz": "UTC"}
RETENTION = {"daily": 7, "weekly": 4, "monthly": 12}
# One subscription (platform OPL-4300), and the same one as a create answers
# it: the secret is on exactly that shape and on no read, so the handler below
# serves WEBHOOK to the reads and WEBHOOK_CREATED to the create and the rotate.
# One API key as the listing shows it, and the mint's answer with the raw key
# once (OPL-5053); whoami for an account-wide key that manages keys.
API_KEY = {
    "id": "key-a1b2c3d4e5f6",
    "name": "ci",
    "prefix": "com_1a2b3c4d…",
    "created_at": "2026-09-20T08:00:00.000Z",
    "last_used_at": None,
    "workspace_id": None,
    "workspace_name": None,
    "manage_keys": False,
}
API_KEY_CREATED = {**API_KEY, "raw": "com_" + "ab" * 24}
WHOAMI = {
    "user": {"id": "usr-1", "email": "dana@example.com", "name": "Dana"},
    "account": {"id": "acc-1", "name": "Acme", "plan": "team", "status": "active"},
    "role": "owner",
    "workspace": None,
    "key": {**API_KEY, "manage_keys": True},
}
# A workspace and one of its members, as `GET workspaces/:id` and
# `GET workspaces/:id/members` answer them (OPL-5057).
WORKSPACE = {"id": "wsp-0123456789ab", "name": "acme", "created_at": "2026-09-01T00:00:00.000Z"}
WORKSPACE_MEMBER = {
    "user_id": "usr-0123456789abcdef",
    "email": "dana@example.com",
    "name": None,
    "role": "member",
    "accepted_at": "2026-09-02T00:00:00.000Z",
    "suspended": False,
}
# A finished lifecycle operation, as `GET operations/:id` answers it (OPL-5055).
OPERATION = {
    "id": "op_0123456789abcdef01234567",
    "kind": "clone",
    "computer_id": "vm-2",
    "state": "succeeded",
    "error": None,
    "created_at": "2026-09-26T08:00:00.000Z",
    "updated_at": "2026-09-26T08:01:10.000Z",
    "finished_at": "2026-09-26T08:01:10.000Z",
}
SIGNATURE = "-----BEGIN SSH SIGNATURE-----\nU1NIU0lH\n-----END SSH SIGNATURE-----\n"
SSH_KEY_CHALLENGE = {
    "challenge": "sshkc-" + "0" * 64,
    "namespace": "mandala-ssh-key",
    "expires_at": "2026-09-16T12:10:00.000Z",
    "sign_command": "printf '%s' 'sshkc-...' | ssh-keygen -Y sign -n mandala-ssh-key -f ~/.ssh/id_ed25519",
}
SSH_KEY = {
    "id": "sshk-74025eba1b658b99",
    "name": "laptop",
    "public_key": "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIGqsBlqrbipXh/7n81gKS46IyjJY7nVv8mGtIAE+v76w",
    "fingerprint": "SHA256:7OR2azJrv1nm44ploDfzY03D/74wXZGn8Qj4fabJDXs",
    "key_type": "ssh-ed25519",
    "created_at": "2026-09-16T12:00:00Z",
    "last_used_at": None,
}
# A computer's public URL (platform OPL-3753), and the listing's envelope.
PUBLIC_URL = {
    "id": "pu-0123456789abcdef",
    "url": "https://cool-thing.mandala.dev",
    "hostname": "cool-thing.mandala.dev",
    "label": "cool-thing",
    "port": 3000,
    "access": "public",
    "disabled": False,
    "created_at": "2026-10-12T00:00:00.000Z",
    "updated_at": "2026-10-12T00:00:00.000Z",
}
PUBLIC_URLS = {
    "enabled": True,
    "base_domain": "mandala.dev",
    "limit": 2,
    "public_urls": [PUBLIC_URL],
}
# A computer's credential gateway binding, and the listing's envelope.
GATEWAY_BINDING = {
    "id": "cgw-0123456789abcdef01234567",
    "computer_id": "vm-1",
    "secret_id": "csec-0123456789abcdef",
    "origin": "https://api.example.com",
    "path_prefix": "/repos/example",
    "methods": ["GET"],
    "auth_header": "authorization",
    "created_at": "2026-10-29T00:00:00.000Z",
    "base_url": "http://gateway.invalid/cgw-0123456789abcdef01234567",
    "placeholder": "placeholder-token",
}
SSH_ACCESS = {
    "computer": "vm-1",
    "enabled": True,
    "available": True,
    "pending": False,
    "key_count": 1,
    "keys_pushed": 1,
    "error": None,
}
# A computer's secret bindings, as `GET computers/:id/secrets` answers them.
SECRET_BINDINGS = {
    "secrets": [
        {
            "secret_id": "csec-0123456789abcdef",
            "revision_id": "csr-0123456789abcdef01234567",
            "env": "API_TOKEN",
        },
        {
            "secret_id": "csec-0123456789abcde0",
            "revision_id": "csr-0123456789abcdef01234568",
            "file": "kubeconfig",
        },
    ],
    "version": 3,
}
# The account's secret store (OPL-4984): one secret, never with a value, and the
# listing that carries it with the store's limits.
SECRET = {
    "id": "csec-0123456789abcdef",
    "name": "OPENAI_API_KEY",
    "workspace_id": None,
    "revision_id": "csr-0123456789abcdef01234567",
    "created_at": "2026-09-20T12:00:00Z",
    "updated_at": "2026-09-20T12:00:00Z",
    "last_used_at": None,
}
SECRET_LIST = {
    "secrets": [SECRET],
    "delivery": True,
    "limits": {
        "name_max_chars": 60,
        "value_max_bytes": 4096,
        "active_per_account": 100,
        "created_per_account": 1000,
    },
}
GUEST_DIRECTORY = {
    "path": "/home/user",
    "entries": [{"name": "notes.txt", "type": "file", "size_bytes": 5}],
    "truncated": False,
    "skipped": 0,
}
SIGNAL_PAGE = {
    "computer": "vm-1",
    "from": "c-0",
    "cursor": "c-1",
    "events": [],
    "more": False,
    "baseline": True,
    "supported": ["computer.started"],
    "retention": "ephemeral",
}
ACTIVITY_ID = "act_0123456789abcdef0123456789abcdef"
ACTIVITY = {
    "activity_id": ACTIVITY_ID,
    "account_id": "acc-1",
    "computer_id": "vm-1",
    "workspace_id": None,
    "channel": "api",
    "route": "exec",
    "action": "exec",
    "state": "completed",
    "received_at": "2026-09-20T12:00:00Z",
    "observed_at": "2026-09-20T12:00:01Z",
    "revision": 2,
    "has_results": True,
}
ACTIVITY_PAGE = {
    "items": [ACTIVITY],
    "next_cursor": None,
    "changes_cursor": "chg-1",
    "gap": False,
    "health": {
        "recording_started_at": "2026-09-01T00:00:00Z",
        "earliest_retained_at": None,
        "count_truncated": False,
        "age_truncated": False,
        "capture": "available",
        "completeness": "best-effort",
        "gap_at": None,
        "recovered_at": None,
    },
}
ACTIVITY_RESULTS = {"activity_id": ACTIVITY_ID, "revision": 2, "more": False, "items": []}
WEBHOOK = {
    "id": "whk-2b7d4c809f3c1a7e",
    "url": "https://ci.example.com/mandala",
    "description": "",
    "events": ["process.exited"],
    "computers": [],
    "enabled": True,
    "disabled_reason": None,
    "disabled_at": None,
    "last_success_at": None,
    "last_failure_at": None,
    "last_status": None,
    "created_at": "2026-09-01T12:00:00.000Z",
    "updated_at": "2026-09-01T12:00:00.000Z",
}
WEBHOOK_CREATED = {**WEBHOOK, "secret": "whsec_bWFuZGFsYS13ZWJob29rLXRlc3QtdmVjdG9yLWtleSE="}
DELIVERY = {
    "id": "whd-9f3c1a7e5b2d4c80",
    "event_type": "webhook.test",
    "computer": "",
    "cursor": "",
    "state": "pending",
    "attempts": 0,
    "next_at": "2026-09-01T12:00:01.000Z",
    "attempted_at": None,
    "last_status": None,
    "last_error": None,
    "delivered_at": None,
    "created_at": "2026-09-01T12:00:00.000Z",
}
# One finished move, in the account-wide envelope the route actually answers.
#
# Two rows, and only one of them this computer's: `Computer.wait_for_move`
# filters `GET /moves` by `computer_id`, and a fixture with a single row would
# be satisfied by a filter that took the first one — which is the bug the
# filter exists to prevent, since a finished move for a different computer stays
# listed for a day. `live: false` is what lets the wait return rather than poll.
MOVES = {
    "moves": [
        {
            "id": "mv-0",
            "computer_id": "vm-other",
            "state": "moving",
            "live": True,
            "started_at": "2026-08-26T11:00:00.000Z",
        },
        {
            "id": "mv-1",
            "computer_id": "vm-1",
            "state": "moved",
            "live": False,
            "started_at": "2026-08-26T12:00:00.000Z",
            "finished_at": "2026-08-26T12:05:00.000Z",
        },
    ]
}
WINDOW = {"id": "0x2600003", "title": "T", "class": "Firefox"}
EXEC_STATUS = {"pid": 4242, "running": False, "exited": True, "exit_code": 0}
USAGE = {
    "period": {
        "start": "2026-08-04T00:00:00Z",
        "end": "2026-09-04T00:00:00Z",
        "source": "subscription",
    },
    "from": "2026-08-04T00:00:00Z",
    "to": "2026-08-22T12:00:00Z",
    "usage": {"run_hours": 1.5, "vcpu_hours": 3, "computers": []},
    "degraded": False,
    "unmetered": False,
    "reported_through": None,
}
# One agent run, over in a frame. The route answers a stream whether or not
# `stream` was set — a non-streaming run is the same body without the framing —
# so the handler below serves this to both, and `agent_once` reads it as JSON.
AGENT_DONE = b'event: done\ndata: {"steps": 1, "stop": "end_turn", "text": "done"}\n\n'
AGENT_RESULT = {"steps": 1, "stop": "end_turn", "text": "done"}
# An agent thread and a background run (OPL-6084), and the pages that list
# them. The run is `completed`, so a wait on it answers at once, and the page
# says there is more so that a walk's `before` is a real id.
THREAD_ID = "thr_0123456789abcdef01234567"
RUN_ID = "run_0123456789abcdef01234567"
SCHEDULE_ID = "sch_0123456789abcdef01234567"
AGENT_SCHEDULE = {
    "id": SCHEDULE_ID,
    "computer_id": "vm-1",
    "thread_id": None,
    "name": None,
    "cron": "0 9 * * *",
    "timezone": "UTC",
    "prompt": "do the thing",
    "model": "claude-sonnet-5-5",
    "max_steps": 20,
    "max_cost_usd": 2,
    "paused": False,
    "paused_reason": None,
    "next_fire_at": "2026-11-24T09:00:00.000Z",
    "last_fire_at": None,
    "last_run_id": None,
    "created_at": "2026-11-22T09:00:00.000Z",
    "updated_at": "2026-11-22T09:00:00.000Z",
    "recent_fires": [],
}
AGENT_THREAD_SUMMARY = {
    "id": THREAD_ID,
    "computer_id": "vm-1",
    "title": "do the thing",
    "turns": 2,
    "created_at": "2026-10-18T12:00:00.000Z",
    "updated_at": "2026-10-18T12:01:00.000Z",
}
AGENT_THREAD = {
    **AGENT_THREAD_SUMMARY,
    "messages": [
        {"role": "user", "text": "do the thing", "created_at": "2026-10-18T12:00:00.000Z"},
        {
            "role": "assistant",
            "text": "done",
            "stop": "end_turn",
            "steps": 1,
            "created_at": "2026-10-18T12:01:00.000Z",
        },
    ],
}
AGENT_RUN = {
    "id": RUN_ID,
    "computer_id": "vm-1",
    "thread_id": THREAD_ID,
    "status": "completed",
    "prompt": "do the thing",
    "model": "claude-sonnet-5-5",
    "max_steps": 20,
    "steps": 1,
    "result": AGENT_RESULT,
    "steps_taken": [{"n": 1, "tool": "computer", "action": "left_click"}],
    "created_at": "2026-10-18T12:00:00.000Z",
    "updated_at": "2026-10-18T12:01:00.000Z",
    "ended_at": "2026-10-18T12:01:00.000Z",
}
# The account's AI credit ledger, one lot, one debit and a further page.
CREDITS = {
    "balance_micros": 4_750_000,
    "available_micros": 4_500_000,
    "held_micros": 250_000,
    "debt_micros": 0,
    "frozen": False,
    "grant": {
        "period_start": "2026-10-01T00:00:00.000Z",
        "period_end": "2026-11-01T00:00:00.000Z",
        "granted_micros": 5_000_000,
        "used_micros": 250_000,
    },
    "lots": [
        {
            "id": "lot-1",
            "kind": "plan_grant",
            "amount_micros": 5_000_000,
            "remaining_micros": 4_750_000,
            "expires_at": "2026-11-01T00:00:00.000Z",
            "created_at": "2026-10-01T00:00:00.000Z",
        }
    ],
    "entries": [
        {
            "id": 7,
            "lot_id": None,
            "kind": "debit",
            "amount_micros": 250_000,
            "debt_micros": 0,
            "model": "claude-sonnet-5-5",
            "run_id": "run-1",
            "step": 1,
            "created_at": "2026-10-09T12:00:00.000Z",
        }
    ],
    "next_before": 7,
}

# One published template, in the platform's own spelling (platform OPL-3789).
#
# `document` as an OBJECT, not the canonical string the store keeps: the platform
# parses it back on the way out so a caller reading a template gets JSON it can
# address. A fixture holding the string would let a decoder that forgot to expect
# an object pass.
PUBLISHED_TEMPLATE = {
    "ref": "acc-1/devbox@1.0.0",
    "doc_digest": "sha256:aaaa",
    "document": {"apiVersion": "mandala/v1", "kind": "Template"},
    "template": {
        "name": "devbox",
        "ref": "acc-1/devbox@1.0.0",
        "label": "My desktop",
        "os": "linux",
        "cpu": 2,
        "ram_mb": 4096,
        "disk_gb": 30,
    },
    "versions": ["1.0.0"],
    "published_at": "2026-08-26T12:00:00.000Z",
}

# What a retire took away (platform OPL-3830). `templates` and `refs_claimed`
# deliberately differ: a retired ref still counts, and a fixture where the two
# agreed would let a decoder that read one field for both pass.
RETIRED_TEMPLATES = {
    "retired": ["acc-1/devbox@1.0.0"],
    "retired_at": "2026-08-26T13:00:00.000Z",
    "versions": [],
    "templates": 0,
    "refs_claimed": 1,
}

TEMPLATE_CHECK = {
    "valid": True,
    "ref": "acc-1/devbox@1.0.0",
    "doc_digest": "sha256:aaaa",
    "build_digest": "sha256:bbbb",
}

TEMPLATE_BUILD = {
    "id": "bld-1",
    "ref": "acc-1/devbox@1.0.0",
    "status": "running",
    "started_at": "2026-08-26T12:00:00.000Z",
}

BUILD_PROGRESS = {
    "id": "bld-1",
    "status": "succeeded",
    "done": True,
    "phase": "published",
    "step": 2,
    "of": 2,
    "steps": [
        {"n": 1, "kind": "apt", "label": "ripgrep", "status": "done"},
        {"n": 2, "kind": "finish", "label": "cleanup", "status": "done"},
    ],
    "note": "",
    "error": "",
    "updated_at": "2026-08-26T12:15:00.000Z",
}

BUILD_EVENTS = (
    b"event: progress\ndata: "
    + json.dumps({**BUILD_PROGRESS, "done": False, "status": "running"}).encode()
    + b"\n\nevent: done\ndata: "
    + json.dumps(BUILD_PROGRESS).encode()
    + b"\n\n"
)


#: One of every OpenAI action an input batch carries.
OPENAI_BATCH: list[mc.OpenAIComputerAction] = [
    {"type": "click", "x": 10, "y": 20, "button": "left", "keys": ["shift"]},
    {"type": "double_click", "x": 10, "y": 20},
    {"type": "move", "x": 30, "y": 40},
    {"type": "drag", "path": [{"x": 1, "y": 2}, {"x": 3, "y": 4}]},
    {"type": "scroll", "x": 5, "y": 6, "scroll_x": 0, "scroll_y": 300},
    {"type": "keypress", "keys": ["ctrl", "c"]},
    {"type": "type", "text": "hello"},
    {"type": "wait"},
    {"type": "screenshot"},
]


#: Every public callable in this SDK that can put a request on the wire, by the
#: class that defines it — read out of the source rather than listed here. See
#: ``surface_inventory``: the completeness check below it counts ROUTES, and a
#: second method on a route somebody else already reaches is invisible to it.
SURFACE = inventory()


def pattern_for(path: str) -> str:
    """Reduce a concrete path to its route shape, as the server's proxy does.

    By position and by parent, never by a regex over the raw path, so an id can
    never be mistaken for a route segment — and the two ids that name something
    *inside* a computer get their own placeholders rather than a second ":id".
    Pinned to exactly position 3 for the same reason the platform pins it: a
    bare "parent is windows" rule makes the word a wildcard parent everywhere,
    and a later literal route like "computers/:id/windows/close-all" could then
    never match, being shadowed by the pattern it reduces to.
    """
    parts = [p for p in path.strip("/").split("/") if p]

    def one(i: int, seg: str) -> str:
        if i and parts[i - 1] in (
            "computers",
            "snapshots",
            "builds",
            "webhooks",
            "ssh-keys",
            "api-keys",
            "secrets",
            "operations",
            "workspaces",
        ):
            # `computers/:id/secrets` is a literal third segment, never an id:
            # only the account store's `secrets/:id` is at position 1.
            if parts[i - 1] == "secrets" and i != 1:
                return seg
            # `challenge` is a literal after `ssh-keys` (platform OPL-6531); no
            # key id is one, since every key id starts `sshk-`.
            if parts[i - 1] == "ssh-keys" and seg == "challenge":
                return seg
            return ":id"
        if i == 3 and parts[0] == "computers" and parts[2] == "activities":
            return ":activity"
        if i == 3 and parts[0] == "computers" and parts[2] == "windows":
            return ":window"
        if i == 3 and parts[0] == "computers" and parts[2] == "exec":
            return ":pid"
        if i == 3 and parts[0] == "computers" and parts[2] == "executions":
            return ":executionId"
        if i == 3 and parts[0] == "computers" and parts[2] == "browser-connections":
            return ":connection"
        if i == 3 and parts[0] == "computers" and parts[2] == "results":
            return ":resultId"
        if i == 3 and parts[0] == "computers" and parts[2] == "artifacts":
            return ":artifactId"
        # A public URL's id (platform OPL-3753), pinned to the same position.
        if i == 3 and parts[0] == "computers" and parts[2] == "public-urls":
            return ":urlId"
        # A credential gateway binding's id, pinned to the same position.
        if i == 3 and parts[0] == "computers" and parts[2] == "credential-gateway":
            return ":binding"
        # An agent thread's and a background run's id, second segment under
        # `agent` only, as the platform pins them.
        if i == 2 and parts[0] == "agent" and parts[1] == "threads":
            return ":thread"
        if i == 2 and parts[0] == "agent" and parts[1] == "runs":
            return ":run"
        if i == 2 and parts[0] == "agent" and parts[1] == "schedules":
            return ":schedule"
        return seg

    # A template ref's two halves, pinned to a THREE-segment path under
    # `templates` — which is what keeps the two-segment literals,
    # `templates/schema` and `templates/validate`, reducing to themselves. The
    # platform's own patternFor pins them the same way and for the same reason,
    # and a mirror that reduced them differently would compare two different
    # tables and call them equal. Two placeholders and not one, because a
    # namespace is an account id and a name is not.
    if len(parts) == 3 and parts[0] == "templates":
        return "templates/:namespace/:name"
    return "/".join(one(i, seg) for i, seg in enumerate(parts))


@pytest.fixture
def client() -> mc.Client:
    return mc.Client("gck_test", base_url=BASE)


@pytest.fixture
def async_client() -> mc.AsyncClient:
    return mc.AsyncClient("gck_test", base_url=BASE)


def api_handler(request: httpx.Request) -> httpx.Response:
    path = request.url.path
    get = request.method == "GET"
    if path.endswith("/workspace"):
        return httpx.Response(
            200,
            json={
                "computer": {
                    **COMPUTER,
                    "workspace_id": json.loads(request.content)["workspace_id"],
                }
            },
        )
    browser_lease = {
        "id": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
        "lifecycle_version": 2,
        "server_time": "2026-10-09T00:50:00Z",
        "attach_expires_at": "2026-10-09T01:00:00Z",
        "lease_expires_at": "2026-10-09T01:20:00Z",
        "absolute_expires_at": "2026-10-09T02:50:00Z",
        "lease_seconds": 1800,
        "idle_timeout_seconds": 0,
    }
    if "/browser-connections/" in path and path.endswith("/renew"):
        return httpx.Response(200, json=browser_lease)
    if path.endswith("/browser-connections"):
        return httpx.Response(
            201,
            json={
                "id": "a" * 32,
                "url": f"wss://api.test{path}/{'a' * 32}/cdp",
                "token": "bcdp_" + "b" * 64,
                "expires_at": "2026-10-09T01:00:00Z",
                **(
                    browser_lease
                    if json.loads(request.content).get("lifecycle_version") == 2
                    else {}
                ),
            },
        )
    if path.endswith("/files/uploads"):
        params = request.url.params
        return httpx.Response(
            200,
            json={"ok": True}
            if request.method == "DELETE"
            else {
                "path": params["path"],
                "upload_id": params["upload_id"],
                "offset": int(params.get("size", "3")),
                "size": int(params.get("size", "3")),
                "complete": True,
            },
        )
    if path.endswith("/files/list"):
        return httpx.Response(200, json=GUEST_DIRECTORY)
    if path.endswith("/signals"):
        return httpx.Response(200, json=SIGNAL_PAGE)
    if "/activities" in path:
        if path.endswith("/activities"):
            return httpx.Response(200, json=ACTIVITY_PAGE)
        if path.endswith("/results"):
            return httpx.Response(200, json=ACTIVITY_RESULTS)
        return httpx.Response(200, json=ACTIVITY)
    # The account's store, which is `secrets` at the root; a computer's
    # bindings are the `/secrets` under `computers/:id`, further down.
    store = path.replace("/api/v1", "", 1)
    if store == "/secrets":
        return httpx.Response(200 if get else 201, json=SECRET_LIST if get else SECRET)
    if store.startswith("/secrets/"):
        return httpx.Response(200, json={"ok": True} if request.method == "DELETE" else SECRET)
    if path.endswith("/screenshot"):
        return httpx.Response(200, content=b"png")
    if path.endswith("/files"):
        return httpx.Response(200, content=b"bytes")
    # Agent threads and background runs (OPL-6084). A run's start is a 202 and
    # its cancel answers the run, as a read does; a thread's delete is an ack.
    if path.endswith("/agent/runs"):
        if get:
            return httpx.Response(200, json={"runs": [AGENT_RUN], "has_more": True})
        return httpx.Response(202, json={**AGENT_RUN, "status": "running", "ended_at": None})
    if "/agent/runs/" in path:
        return httpx.Response(200, json=AGENT_RUN)
    # Agent schedules: a listing is a page, a delete an ack, anything else the schedule.
    if path.endswith("/agent/schedules"):
        if get:
            return httpx.Response(200, json={"schedules": [AGENT_SCHEDULE], "has_more": True})
        return httpx.Response(201, json=AGENT_SCHEDULE)
    if "/agent/schedules/" in path:
        return httpx.Response(
            200, json={"ok": True} if request.method == "DELETE" else AGENT_SCHEDULE
        )
    if path.endswith("/agent/threads"):
        return httpx.Response(200, json={"threads": [AGENT_THREAD_SUMMARY], "has_more": True})
    if "/agent/threads/" in path:
        return httpx.Response(
            200, json={"ok": True} if request.method == "DELETE" else AGENT_THREAD
        )
    if path.endswith("/agent"):
        # The streaming and non-streaming forms are one route and one handler
        # here, told apart by what the caller asked for — which is the same
        # thing the platform does with `stream`.
        if json.loads(request.content or b"{}").get("stream"):
            return httpx.Response(
                200, content=AGENT_DONE, headers={"Content-Type": "text/event-stream"}
            )
        return httpx.Response(200, json=AGENT_RESULT)
    if path.endswith("/retained-output"):
        return httpx.Response(
            201, json=result_manifest(execution_id=path.split("/executions/", 1)[1].split("/")[0])
        )
    # A computer's retained listings (no parameters), before the per-id routes.
    if path.endswith("/results") and get:
        return httpx.Response(200, json=RESULT_LISTING)
    if path.endswith("/artifacts") and get:
        return httpx.Response(200, json=ARTIFACT_LISTING)
    if "/results/" in path:
        if request.method == "DELETE":
            return httpx.Response(204)
        if path.endswith("/output"):
            return page(b"", offset=int(request.url.params["offset"]))
        return httpx.Response(200, json=result_manifest())
    if path.endswith("/artifacts") and request.method == "POST":
        body = json.loads(request.content)
        association = (
            {
                "kind": "caller_selected",
                "execution_id": body["execution_id"],
                "verified_at": "2026-09-16T12:00:00.123456789Z",
            }
            if "execution_id" in body
            else None
        )
        return httpx.Response(201, json=artifact_manifest(execution_association=association))
    if "/artifacts/" in path:
        if request.method == "DELETE":
            return httpx.Response(204)
        if path.endswith("/download"):
            return download(b"abc")
        return httpx.Response(200, json=artifact_manifest())
    if path.endswith("/exec"):
        if (
            json.loads(request.content).get("retain_output") is not None
            and json.loads(request.content).get("retain_output") is not False
        ):
            return httpx.Response(
                200,
                json={
                    "exit_code": 0,
                    "stdout_b64": "",
                    "stderr_b64": "",
                    "timed_out": False,
                    "out_truncated": False,
                    "err_truncated": False,
                    "result_id": RESULT_ID,
                },
            )
        return httpx.Response(
            200,
            json={
                "exit_code": 0,
                "stdout_b64": "",
                "stderr_b64": "",
                "timed_out": False,
                "pid": 4242,
            },
        )
    if "/executions/" in path:
        identity = path.split("/executions/", 1)[1].split("/")[0]
        if path.endswith("/output"):
            return httpx.Response(
                200,
                json={
                    "execution_id": identity,
                    "stdout_b64": "",
                    "stderr_b64": "",
                    "stdout_offset": int(request.url.params["stdout_offset"]),
                    "stderr_offset": int(request.url.params["stderr_offset"]),
                    "stdout_more": False,
                    "stderr_more": False,
                    "diagnostic_b64": "",
                    "diagnostic_truncated": False,
                },
            )
        return httpx.Response(
            200,
            json={
                "execution_id": identity,
                "computer_id": "vm-1",
                "pid": 4242,
                "status": "running",
                "started_at": "2026-09-15T12:00:00Z",
                "output_source": "volatile_guest_files",
            },
        )
    if "/exec/" in path:
        return httpx.Response(200, json=EXEC_STATUS)
    # Both verbs on one path, told apart by the method: the read answers text
    # and the write answers an ack, and a mock that gave both one shape would
    # let a decoder reading the wrong field pass.
    if path.endswith("/clipboard"):
        return httpx.Response(200, json={"text": "on the clipboard"} if get else {"ok": True})
    if path.endswith("/windows"):
        return httpx.Response(200, json={"windows": [WINDOW]})
    # An OpenAI batch (a JSON array) answers the batch: every action completed,
    # one result each, and the desktop after it when asked.
    if path.endswith("/input") and isinstance(json.loads(request.content), list):
        sent = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "ok": True,
                "completed": len(sent),
                "results": [{"ok": True} for _ in sent],
                **(
                    {"context": {"windows": [WINDOW], "focused": WINDOW}}
                    if request.url.params.get("context") == "1"
                    else {}
                ),
            },
        )
    # An input call that asked for the desktop afterwards (OPL-5472) gets it, in
    # the platform's shape; one that did not falls through to the plain ack.
    if path.endswith("/input") and request.url.params.get("context") == "1":
        return httpx.Response(
            200, json={"ok": True, "context": {"windows": [WINDOW], "focused": WINDOW}}
        )
    if "/windows/" in path:
        return httpx.Response(200, json={"ok": True, "window": WINDOW, "gone": False})
    if path.endswith("/templates/schema"):
        return httpx.Response(200, json={"$id": f"{BASE}/templates/schema"})
    if path.endswith("/templates/validate"):
        return httpx.Response(200, json=TEMPLATE_CHECK)
    if path.endswith("/builds/bld-1/events"):
        return httpx.Response(
            200, content=BUILD_EVENTS, headers={"Content-Type": "text/event-stream"}
        )
    if path.endswith("/progress"):
        return httpx.Response(200, json=BUILD_PROGRESS)
    if path.endswith("/builds"):
        return httpx.Response(200, json=[TEMPLATE_BUILD] if get else TEMPLATE_BUILD)
    if "/builds/" in path:
        return httpx.Response(200, json=TEMPLATE_BUILD)
    if path.endswith(("/templates", "/sizes")):
        # A publish is a POST to the collection and answers with the one
        # template it stored, the same way a snapshot POST does below.
        return httpx.Response(200, json=[] if get else PUBLISHED_TEMPLATE)
    # The store's ref route, which is three segments and is therefore NOT
    # `/templates`. DELETE and GET answer different shapes, which is the point:
    # a retire has no document left to hand back.
    if "/templates/" in path:
        return httpx.Response(
            200, json=RETIRED_TEMPLATES if request.method == "DELETE" else PUBLISHED_TEMPLATE
        )
    # Collections list on GET and return a single object on POST — getting this
    # backwards is what made the first version of this test fail.
    if path.endswith("/snapshots"):
        # Three shapes on two routes: the account-wide GET lists, a computer's
        # GET answers holdings — a count, a size and a fingerprint, not a
        # listing — and the POST returns the one snapshot it took.
        if not get:
            return httpx.Response(200, json=SNAPSHOT)
        return httpx.Response(200, json=HOLDINGS if "/computers/" in path else [SNAPSHOT])
    if path.endswith("/account"):
        return httpx.Response(200, json=account_report())
    if path.endswith("/account/audit"):
        return httpx.Response(200, json=AUDIT_LOG_PAGE)
    # The read and the cancel answer different shapes: only the cancel says
    # what became of renewal.
    if path.endswith("/account/closure"):
        return httpx.Response(200, json=ACCOUNT_CLOSURE)
    if path.endswith("/account/closure/cancel"):
        return httpx.Response(
            200,
            json={**ACCOUNT_CLOSURE, "status": "none", "cancellable": False, "renewal": "restored"}
            | dict.fromkeys(("requested_at", "requested_by", "purge_at")),
        )
    if path.endswith("/account/policy"):
        return httpx.Response(200, json=ACCOUNT_POLICY)
    if path.endswith("/account/audit/export"):
        jsonl = request.url.params.get("format") == "jsonl"
        return httpx.Response(
            200,
            content=b'{"id":"aud_1"}\n' if jsonl else b"id,time\r\n",
            headers={
                "content-type": "application/x-ndjson" if jsonl else "text/csv; charset=utf-8",
                "x-audit-complete": "true",
            },
        )
    if path.endswith("/usage"):
        return httpx.Response(200, json=USAGE)
    if path.endswith("/credits"):
        return httpx.Response(200, json=CREDITS)
    if path.endswith("/moves"):
        return httpx.Response(200, json=MOVES)
    if path.endswith("/retention"):
        return httpx.Response(200, json=RETENTION)
    if path.endswith("/schedule"):
        return httpx.Response(200, json=SCHEDULE)
    # Eight routes, four shapes: the collection lists on GET and answers the
    # created subscription WITH its secret on POST; a rotate is the other route
    # carrying the secret; a test answers the one delivery it queued and the
    # deliveries route lists them; every other read or write on one
    # subscription answers the subscription, and a delete answers an ack.
    if path.endswith("/webhooks"):
        return httpx.Response(200 if get else 201, json=[WEBHOOK] if get else WEBHOOK_CREATED)
    if path.endswith("/deliveries"):
        return httpx.Response(200, json=[DELIVERY])
    if path.endswith("/rotate"):
        return httpx.Response(200, json=WEBHOOK_CREATED)
    if path.endswith("/test"):
        return httpx.Response(202, json=DELIVERY)
    if "/webhooks/" in path:
        return httpx.Response(200, json={"ok": True} if request.method == "DELETE" else WEBHOOK)
    # The caller's keys: the collection lists on GET and answers the one key it
    # registered on POST; a delete answers an ack. A computer's SSH setting is
    # one shape on both verbs.
    if path.endswith("/operations"):
        return httpx.Response(200, json={"operations": [OPERATION], "next_cursor": None})
    if "/operations/" in path:
        return httpx.Response(200, json=OPERATION)
    if path.endswith("/whoami"):
        return httpx.Response(200, json=WHOAMI)
    # A create is a 201 and the workspace; a delete is the ack with the count of
    # keys it revoked (OPL-5473).
    if path.endswith("/workspaces"):
        return httpx.Response(200 if get else 201, json=[WORKSPACE] if get else WORKSPACE)
    if "/workspaces/" in path:
        if request.method == "DELETE":
            return httpx.Response(200, json={"ok": True, "revoked_keys": 2})
        return httpx.Response(
            200, json=[WORKSPACE_MEMBER] if path.endswith("/members") else WORKSPACE
        )
    if path.endswith("/api-keys"):
        if get:
            return httpx.Response(200, json=[API_KEY])
        # Limits asked for are echoed back, as a server that applied them does.
        sent = json.loads(request.content)
        echo: dict[str, object] = {}
        if "expires_at" in sent:
            echo["expires_at"] = sent["expires_at"]
        if "expires_in_hours" in sent:
            echo["expires_at"] = datetime.now(timezone.utc).isoformat()
        if "computer_ids" in sent:
            echo["computer_ids"] = sent["computer_ids"]
        return httpx.Response(201, json={**API_KEY_CREATED, **echo})
    if "/api-keys/" in path:
        return httpx.Response(200, json={"ok": True})
    if path.endswith("/ssh-keys"):
        return httpx.Response(200 if get else 201, json=[SSH_KEY] if get else SSH_KEY)
    if path.endswith("/ssh-keys/challenge"):
        return httpx.Response(201, json=SSH_KEY_CHALLENGE)
    if "/ssh-keys/" in path:
        return httpx.Response(200, json={"ok": True})
    if path.endswith("/ssh"):
        return httpx.Response(200, json=SSH_ACCESS)
    if path.endswith("/guest-token"):
        setting = {
            "enabled": not get,
            "active_tokens": 0,
            "token_url": "http://10.100.0.1:17842/identity/token",
        }
        return httpx.Response(200, json=setting if get else {**setting, "revoked": 0})
    # A computer's public URLs: the listing and a create on the collection, one
    # URL on a change, an ack on a delete.
    if path.endswith("/public-urls"):
        return httpx.Response(200 if get else 201, json=PUBLIC_URLS if get else PUBLIC_URL)
    if "/public-urls/" in path:
        return httpx.Response(200, json={"ok": True} if request.method == "DELETE" else PUBLIC_URL)
    # A computer's credential gateway: the listing and a create on the
    # collection, an ack on a revoke.
    if path.endswith("/credential-gateway"):
        return httpx.Response(
            200 if get else 201, json={"bindings": [GATEWAY_BINDING]} if get else GATEWAY_BINDING
        )
    if "/credential-gateway/" in path:
        return httpx.Response(200, json={"ok": True})
    if path.endswith("/secrets"):
        return httpx.Response(200, json=SECRET_BINDINGS)
    if path.endswith("/computers"):
        return httpx.Response(200, json=[COMPUTER] if get else _with_end_time(request))
    return httpx.Response(200, json=COMPUTER if get else _with_end_time(request))


def _with_end_time(request: httpx.Request) -> dict[str, object]:
    """A computer, carrying an end time when the request set one, as a server
    that applied it answers."""
    try:
        sent = json.loads(request.content or b"{}")
    except ValueError:
        return COMPUTER
    if not isinstance(sent, dict):
        return COMPUTER
    if isinstance(sent.get("ends_at"), str):
        return {**COMPUTER, "ends_at": sent["ends_at"]}
    if isinstance(sent.get("ends_in_hours"), (int, float)):
        ends = datetime.now(timezone.utc) + timedelta(hours=sent["ends_in_hours"])
        return {**COMPUTER, "ends_at": ends.isoformat()}
    return COMPUTER


def sent_parameters(calls: object) -> dict[str, set[str]]:
    """Every documented parameter the recorded calls actually carried, by route.

    Read off the requests rather than off the source, because what the SDK sends
    is the only thing a user experiences. Headers are matched against
    DOCUMENTED_HEADERS alone: every request also carries an ``Authorization`` and
    an ``Accept`` this SDK wrote for itself, and neither is a parameter anyone
    chose.
    """
    found: dict[str, set[str]] = {}
    for call in calls:  # type: ignore[attr-defined]
        request = call.request
        route = f"{request.method} {pattern_for(request.url.path.replace('/api/v1', '', 1))}"
        names = found.setdefault(route, set())
        names.update(f"query:{key}" for key, _ in request.url.params.multi_items())
        names.update(f"header:{h}" for h in DOCUMENTED_HEADERS if h in request.headers)
        if request.headers.get("content-type", "").startswith("application/json"):
            body = json.loads(request.content or b"null")
            if isinstance(body, dict):
                names.update(f"body:{key}" for key in body)
            # An array body (an OpenAI input batch): each object's fields are
            # the route's body parameters as much as a lone object's are.
            if isinstance(body, list):
                names.update(
                    f"body:{key}" for item in body if isinstance(item, dict) for key in item
                )
    return found


def called_routes(calls: object) -> set[tuple[str, str]]:
    return {
        (call.request.method, pattern_for(call.request.url.path.replace("/api/v1", "", 1)))
        for call in calls  # type: ignore[attr-defined]
    }


def exercise_everything(client: mc.Client) -> None:
    """Call every method the SDK exposes that performs a request."""
    client.templates.list()
    # The document format, and the store on top of it (platform OPL-3568,
    # OPL-3789, OPL-3830). Both spellings of the ref routes, because `version` is
    # a parameter like any other and a call that never sends one is the gap the
    # parameter half of this test exists to see.
    client.templates.schema()
    client.templates.validate("apiVersion: mandala/v1")
    client.templates.publish("apiVersion: mandala/v1")
    client.templates.get("acc-1", "devbox")
    client.templates.get("acc-1", "devbox", version="1.0.0")
    client.templates.retire("acc-1", "devbox", version="1.0.0")
    client.templates.retire("acc-1", "devbox")
    # Compiling one (platform OPL-3791, OPL-3794). `no_reuse` on one of the two,
    # for the same reason.
    client.builds.start("apiVersion: mandala/v1")
    client.builds.start("apiVersion: mandala/v1", no_reuse=True)
    client.builds.list()
    # Both spellings, the way the computer listing is exercised below: a build
    # listing fails closed on a degraded fleet like every other fan-out, and
    # OPL-3840 is what made the way out of it something a client can send.
    client.builds.list(allow_partial=True)
    client.builds.get("bld-1")
    client.builds.cancel("bld-1")
    client.builds.progress("bld-1")
    # The poll on top of progress. It shares `GET builds/:id/progress` with the
    # call above, so the route half of this file cannot tell whether it was ever
    # driven — see `surface_inventory`, which is what does.
    client.builds.wait("bld-1")
    for _ in client.builds.events("bld-1"):
        break
    client.sizes.list()
    client.computers.list()
    client.computers.get("vm-1")
    c = client.computers.create(template="base")
    client.computers.launch(template="base")
    # Everything a create can name, in the two shapes that are allowed: a size
    # stands in for a template and a shape together, so it cannot be combined
    # with the four it replaces.
    client.computers.create(
        name="dev",
        template="base",
        template_transfer="prepare-token",
        cpu=2,
        ram_mb=4096,
        disk_gb=40,
        resolution="1920x1080",
        start=False,
    )
    client.computers.create(size="small")
    # Into a workspace, by an account-wide key (OPL-5543).
    client.computers.create(template="base", workspace_id="wsp-0123456789ab")
    # An end time, as a time and as hours from now.
    client.computers.create(template="base", ends_at="2026-11-01T12:00:00Z")
    client.computers.create(template="base", ends_in_hours=1.5)
    # Secrets bound at create, one as a variable and one as a file.
    client.computers.create(
        template="base",
        secrets=[
            {"secret_id": "csec-0123456789abcdef", "env": "API_TOKEN"},
            {"secret_id": "csec-0123456789abcde0", "file": "kubeconfig"},
        ],
    )
    # A browser proxy at create, with its bypass list (OPL-5144).
    client.computers.create(
        template="base",
        browser_proxy={"server": "http://proxy.example.com:3128", "bypass": ["<local>"]},
    )
    # An egress proxy at create, with its credentials (OPL-5246).
    client.computers.create(
        template="base",
        egress_proxy={
            "server": "https://proxy.example.com:3128",
            "credentials_secret_id": "csec-0123456789abcdef",
        },
    )
    # The create/delete pair as one scope. Both its routes are reached by their
    # own methods elsewhere here, so nothing but the inventory sees this line.
    with client.computers.ephemeral(template="base"):
        pass
    c.refresh()
    # The readiness waits, which poll routes the calls around them already
    # reach: `GET computers/:id` for most and `POST computers/:id/exec` for the
    # guest and desktop probes.
    c.wait_until_built()
    c.wait_until_running()
    c.wait_for_guest()
    c.wait_for_desktop()
    c.wait_for_secrets()
    c.wait_for_browser_proxy()
    c.wait_for_egress_proxy()
    c.start()
    c.start(resume_only=True)
    c.stop()
    c.stop(force=True)
    c.suspend()
    c.restart()
    c.clone(name="copy")
    c.rename("renamed")
    c.move_to_workspace(WORKSPACE["id"])
    c.move_to_workspace(None)
    c.screenshot()
    c.screenshot(width=320)
    c.screenshot(fresh=True)
    c.screenshot(region=(0, 0, 640, 400), scale=0.5, format="jpeg", quality=60)
    c.screenshot_info(width=320)
    c.screenshot(capture="0123456789abcdef", region=(0, 0, 640, 400))
    c.move(1, 2)
    c.click(1, 2)
    c.right_click(1, 2)
    c.middle_click(1, 2)
    c.double_click(1, 2)
    c.triple_click(1, 2)
    c.click(1, 2, "shift")
    c.click(1, 2, count=3, context=True)
    c.click()
    c.drag(9, 9, from_x=1, from_y=2)
    c.mouse_down(1, 2)
    c.mouse_up()
    c.scroll(1, 2, direction="up")
    c.scroll(1, 2, direction="right", modifiers=("shift",))
    c.type("hi")
    c.paste("Café")
    c.paste("ls", shift=True)
    # An OpenAI batch, every action type in one, and again asking for context.
    c.input_batch(OPENAI_BATCH)
    c.input_batch([{"type": "wait"}], context=True)
    # The screen after a batch (OPL-7059): the settle and every shape name.
    c.input_batch(
        [{"type": "wait"}],
        screenshot={"settle_ms": 0, "scale": 0.5, "format": "jpeg", "quality": 60},
    )
    c.input_batch([{"type": "wait"}], screenshot={"width": 640})
    c.key("ctrl", "c")
    c.hold_key("shift", seconds=1)
    c.wait(1)
    c.cursor_position()
    c.exec("true")
    c.exec("true", retain_output={"max_bytes_per_stream": 64, "retention_seconds": 60})
    c.retain_execution_output(EXECUTION_ID, max_bytes_per_stream=64, retention_seconds=60)
    c.result(RESULT_ID)
    c.result_output(RESULT_ID, stream="stdout", offset=0, limit=64)
    c.delete_result(RESULT_ID)
    c.results()
    c.publish_artifact(
        "/tmp/a",
        expected_size=3,
        expected_sha256=artifact_manifest()["sha256"],
        execution_id=EXECUTION_ID,
        max_bytes=64,
        retention_seconds=60,
    )
    c.artifact(ARTIFACT_ID)
    c.download_artifact(ARTIFACT_ID, max_bytes=64)
    c.delete_artifact(ARTIFACT_ID)
    c.artifacts()
    c.exec("true", cwd="/tmp", env={"CI": "1"})
    # `desktop` is the wire's `session`, and the only value it takes.
    c.exec("true", desktop=True)
    # Sugar over the exec above, and therefore invisible to the route check.
    c.open("https://example.com")
    job = c.start_exec("sleep 60")
    job.poll()
    job.kill()
    c.background_command(4242).poll()
    c.execution("exec_0123456789abcdef0123456789abcdef")
    c.execution_output(
        "exec_0123456789abcdef0123456789abcdef", stdout_offset=7, stderr_offset=13, limit=1024
    )
    c.windows()
    c.windows(include_all=True)
    c.window_action("0x2600003", "focus")
    c.window_action("0x2600003", "move", x=10, y=20)
    c.window_action("0x2600003", "resize", width=800, height=600)

    c.clipboard()
    c.set_clipboard("on the clipboard")
    c.resize(cpu=4, ram_mb=8192)
    c.resize(disk_gb=64)
    # All three sizing fields in one call: the platform reads exactly these off a
    # move body, and the parameter sweep is what proves the SDK sends them.
    # `move` on the handle is the mouse pointer — see Computer.relocate.
    c.relocate(ram_mb=26000, cpu=2, disk_gb=64)
    # The wait on the move, which reads the same account-wide listing as
    # `moves.list()` below and is a different method for doing it.
    c.wait_for_move()
    client.moves.list()
    client.account.read()
    # A pending closure (OPL-7187): the read, and the cancel. Neither takes a
    # parameter or a body.
    client.account.closure()
    client.account.cancel_closure()
    # The policy switches: the read, and a write naming every switch.
    client.account.policy()
    client.account.update_policy(
        disable_agent=True, disable_snapshot_schedules=False, require_mfa=True
    )
    # The audit log (OPL-7140): a bare page, then every filter and paging
    # parameter; the export in its default format, then every one it takes.
    client.account.audit_log.list()
    client.account.audit_log.list(
        since=datetime(2026, 12, 1, tzinfo=timezone.utc),
        until="2026-12-09",
        actor="dev@example.com",
        action="computer.*",
        target="vm-1",
        cursor="c1",
        limit=10,
    )
    client.account.audit_log.export()
    client.account.audit_log.export(
        from_="2026-12-01",
        to=datetime(2026, 12, 9, tzinfo=timezone.utc),
        actor="usr-1",
        action="api_key.revoked",
        target="key-1",
        cursor="c2",
        format="jsonl",
    )
    # Both bounds, because a call that names neither cannot show the parameter
    # sweep that this SDK can send either.
    client.usage.read()
    client.usage.read(since=datetime(2026, 8, 1, tzinfo=timezone.utc), until="2026-08-22T00:00:00Z")
    # The newest page, and an older one of a chosen size.
    client.credits.read()
    client.credits.read(before=7, limit=10)
    c.set_idle_suspend(15)
    c.set_idle_suspend(None)
    c.set_end_time(datetime(2026, 11, 1, 12, tzinfo=timezone.utc))
    c.set_end_time(ends_in_hours=2)
    c.set_end_time(None)
    c.set_browser_proxy({"server": "socks5://127.0.0.1:1080"})
    c.set_browser_proxy(None)
    c.set_egress_proxy({"server": "socks5://proxy.example.com:1080"})
    c.set_egress_proxy(None)
    c.read_file("/home/user/out.txt")
    c.read_text_file("/home/user/out.txt")
    c.read_file_part("/home/user/out.txt", offset=0, length=1024)
    c.read_file_part("/var/log/build.log", offset=-4096)
    c.download_file("/home/user/out.txt", io.BytesIO())
    c.write_file("/home/user/in.txt", b"hello")
    # Create-only: sent only when asked for (OPL-4994).
    c.write_file("/home/user/new.txt", b"hello", overwrite=False)
    # A transfer that refuses to resume the computer (OPL-5026), both halves.
    c.read_file("/home/user/out.txt", no_wake=True)
    c.write_file("/home/user/in.txt", b"hello", no_wake=True)
    c.list_directory("/home/user")
    c.write_file_chunk(
        "/tmp/large", b"abc", upload_id="a" * 32, offset=0, size=3, overwrite=False, no_wake=True
    )
    c.file_upload("/tmp/large", "a" * 32, no_wake=True)
    c.cancel_file_upload("/tmp/large", "a" * 32, no_wake=True)
    c.upload_file("/tmp/large", io.BytesIO(b"abc"), size=3)
    # Passive history (OPL-5026): signals and API activity.
    c.signals()
    c.signals("c-1", limit=10)
    c.activities()
    c.activities("chg-1", changes=True)
    c.activity(ACTIVITY_ID)
    c.activity_results(ACTIVITY_ID)
    c.snapshot()
    c.snapshot(memory=True, name="before-upgrade")
    c.snapshots()
    c.snapshots(include_unfinished=True, allow_partial=True)
    c.snapshot_holdings()
    c.schedule()
    c.set_schedule(enabled=True, hour=4, tz="UTC")
    c.clear_schedule()
    c.agent("do the thing", model_key="sk-ant-test")
    c.agent(
        "do the thing",
        model_key="sk-ant-test",
        system="be brief",
        max_steps=5,
        model="m",
        provider="anthropic",
    )
    c.agent_once("do the thing", model_key="sk-ant-test")
    # A funded run: no key, so no X-Model-Key, and the cost cap it may carry.
    c.agent("do the thing", max_cost_usd=0.5)
    # The streaming entry point the two calls above wait out for you. All three
    # are `POST computers/:id/agent`, so the route check sees one method here.
    with closing(c.agent_stream("do the thing", model_key="sk-ant-test")) as events:
        for _ in events:
            break
    # Threads (OPL-6084): continuing one, keeping none, and a conversation the
    # caller keeps itself — which cannot be sent with a thread.
    c.agent("do the thing", model_key="sk-ant-test", thread_id=THREAD_ID, store=True)
    c.agent_once(
        "do the thing",
        model_key="sk-ant-test",
        store=False,
        messages=[{"role": "user", "content": "hi"}, {"role": "assistant", "content": "hello"}],
    )
    # A background run from the handle and by id, every field on one of them,
    # and the conversation on the other.
    c.start_agent_run(
        "do the thing",
        model_key="sk-ant-test",
        system="be brief",
        max_steps=5,
        model="m",
        provider="anthropic",
        max_cost_usd=0.5,
        thread_id=THREAD_ID,
    )
    run = client.agent_runs.start(
        c.id, "do the thing", messages=[{"role": "user", "content": "hi"}]
    )
    client.agent_runs.get(run.id)
    client.agent_runs.list()
    client.agent_runs.list(computer_id=c.id, status="completed", limit=5, before=RUN_ID)
    client.agent_runs.wait(run)
    client.agent_runs.cancel(run.id)
    # Agent schedules: every field on the create and on a change, the listing
    # with each parameter, a read, a pause, a resume and the delete.
    sch = client.agent_schedules.create(
        c.id,
        "0 9 * * *",
        "do the thing",
        timezone="UTC",
        model="claude-sonnet-5-5",
        provider="anthropic",
        max_steps=5,
        max_cost_usd=1,
        thread_id=THREAD_ID,
        name="nightly",
        paused=False,
    )
    client.agent_schedules.update(
        sch.id,
        cron="0 10 * * *",
        prompt="do another thing",
        timezone="Europe/London",
        model="claude-opus-5-5",
        provider="anthropic",
        max_steps=6,
        max_cost_usd=2,
        thread_id=None,
        name=None,
        paused=True,
    )
    client.agent_schedules.list()
    client.agent_schedules.list(computer_id=c.id, limit=5, before=SCHEDULE_ID)
    client.agent_schedules.get(sch.id)
    client.agent_schedules.pause(sch.id)
    client.agent_schedules.resume(sch.id)
    client.agent_schedules.delete(sch.id)
    client.agent_threads.list()
    client.agent_threads.list(computer_id=c.id, limit=5, before=THREAD_ID)
    client.agent_threads.get(THREAD_ID)
    client.agent_threads.delete(THREAD_ID)
    client.computers.list(allow_partial=True)
    # The listing narrowed to one lifecycle state, and narrowed to a TERMINAL
    # one: `deleted` and `lost` are answered from the platform's record alone
    # and are the only rows this parameter is the sole way to see.
    client.computers.list(state="deleted")
    # One workspace's computers, and the ones in none (OPL-5543).
    client.computers.list(workspace_id="wsp-0123456789ab")
    client.computers.list(workspace_id="unassigned")
    client.snapshots.list()
    client.snapshots.list(include_unfinished=True, allow_partial=True)
    client.snapshots.restore("snap-1")
    client.snapshots.clone("snap-1", name="from-snap")
    client.snapshots.clone("snap-1", memory=False, inherit_secrets=True)
    # Both waits on the deletion (OPL-4576). The default polls the listing for
    # the row's absence, so it is sent against an id the mock does not list —
    # SNAPSHOT is `snap-1`, and a deletion of that one would poll until its
    # half-hour deadline. `wait=False` is the escape, and neither sends a
    # parameter the other does not.
    client.snapshots.delete("snap-2")
    client.snapshots.delete("snap-1", wait=False)
    # The other half of the schedule: when they are taken is a computer's, how
    # long they are kept is the account's.
    client.snapshots.retention()
    # Account webhooks (platform OPL-3923, OPL-4300). Every field on the create
    # and, separately, on the update — the update sends only what is named, so
    # one call naming all five is what puts each of them on the wire.
    client.webhooks.list()
    client.webhooks.create("https://ci.example.com/mandala")
    client.webhooks.create(
        "https://ci.example.com/mandala",
        description="CI",
        events=["process.exited"],
        computers=["vm-1"],
        enabled=False,
    )
    client.webhooks.get("whk-2b7d4c809f3c1a7e")
    client.webhooks.update("whk-2b7d4c809f3c1a7e", enabled=True)
    client.webhooks.update(
        "whk-2b7d4c809f3c1a7e",
        url="https://ci.example.com/other",
        description="",
        events=[],
        computers=[],
        enabled=False,
    )
    client.webhooks.rotate("whk-2b7d4c809f3c1a7e")
    client.webhooks.test("whk-2b7d4c809f3c1a7e")
    client.webhooks.deliveries("whk-2b7d4c809f3c1a7e")
    client.webhooks.deliveries(
        "whk-2b7d4c809f3c1a7e", before="whd-0123456789abcdef", limit=10, state="exhausted"
    )
    client.webhooks.delete("whk-2b7d4c809f3c1a7e")
    # SSH access: the caller's keys, with and without a label, and one
    # computer's switch in both directions.
    client.ssh_keys.list()
    client.ssh_keys.add(SSH_KEY["public_key"])
    client.ssh_keys.add(SSH_KEY["public_key"], name="laptop")
    issued = client.ssh_keys.challenge()
    client.ssh_keys.add(
        SSH_KEY["public_key"], challenge=issued.challenge, signature=SIGNATURE, replaces=None
    )
    client.ssh_keys.remove(SSH_KEY["id"])
    connection = c.create_browser_connection(session_policy=mc.BrowserSessionPolicy())
    c.renew_browser_connection(connection.id)
    c.revoke_browser_connection(connection.id)
    c.ssh_access()
    c.set_ssh_access(True)
    c.set_ssh_access(False)
    c.guest_token_setting()
    c.set_guest_token_enabled(True)
    c.public_urls()
    served = c.create_public_url(3000, label="cool-thing", access="private")
    c.update_public_url(served.id, port=8000, access="public")
    c.delete_public_url(served.id)
    client.public_urls.list(c.id)
    served_by_id = client.public_urls.create(c.id, 3000, label="cool-thing", access="private")
    client.public_urls.update(c.id, served_by_id.id, port=8000, access="public")
    client.public_urls.delete(c.id, served_by_id.id)
    gateway = {
        "secret_id": "csec-0123456789abcdef",
        "origin": "https://api.example.com",
        "path_prefix": "/repos/example",
        "methods": ["GET", "POST"],
        "auth_header": "x-api-key",
    }
    c.credential_gateway_bindings()
    bound_api = c.create_credential_gateway_binding(**gateway)
    c.delete_credential_gateway_binding(bound_api.id)
    client.credential_gateway.list(c.id)
    bound_by_id = client.credential_gateway.create(c.id, **gateway)
    client.credential_gateway.delete(c.id, bound_by_id.id)
    # A computer's secret bindings, read and replaced against the version read.
    bound = c.secrets()
    c.set_secrets(
        [{"secret_id": "csec-0123456789abcdef", "env": "API_TOKEN"}], version=bound.version
    )
    # The account's secret store (OPL-4984): every field on every route, and the
    # create-or-replace convenience on top of the list, the create and the
    # replace.
    client.secrets.list()
    client.secrets.list(workspace_id="ws-1")
    client.secrets.get(SECRET["id"])
    client.secrets.get(SECRET["id"], workspace_id="ws-1")
    client.secrets.create("OPENAI_API_KEY", "sk-test")
    client.secrets.create("OPENAI_API_KEY", "sk-test", workspace_id="ws-1")
    client.secrets.replace(SECRET["id"], "sk-new", revision_id=SECRET["revision_id"])
    client.secrets.replace(
        SECRET["id"], "sk-new", revision_id=SECRET["revision_id"], workspace_id="ws-1"
    )
    client.secrets.set("OPENAI_API_KEY", "sk-new")
    client.secrets.delete(SECRET["id"], revision_id=SECRET["revision_id"])
    client.secrets.delete(SECRET["id"], revision_id=SECRET["revision_id"], workspace_id="ws-1")
    # Who the credential is, and the holder's keys (OPL-5053).
    client.account.whoami()
    client.api_keys.list()
    client.api_keys.create()
    client.api_keys.create(name="ci", workspace_id="wsp-1")
    client.api_keys.create(expires_at="2026-11-01T12:00:00Z", computer_ids=["vm-1"])
    client.api_keys.create(expires_in_hours=24)
    client.api_keys.revoke(API_KEY["id"])
    # The account's workspaces, read only (OPL-5057).
    client.workspaces.list()
    client.workspaces.get(WORKSPACE["id"])
    client.workspaces.members(WORKSPACE["id"])
    # And their writes (OPL-5473).
    client.workspaces.create("acme-2")
    client.workspaces.rename(WORKSPACE["id"], "acme-3")
    client.workspaces.delete(WORKSPACE["id"])
    # Lifecycle operations (OPL-5055): a read, a page with every parameter it
    # sends, and the wait over the read.
    client.operations.get(OPERATION["id"])
    client.operations.list()
    client.operations.list(computer_id="vm-1", limit=5, cursor="op_00000000000000000000000a")
    client.operations.list(idempotency_key="create-7f3a")
    client.operations.wait(OPERATION["id"])
    c.delete(purge_snapshots=True, expect="fp-abc")
    c.delete()


async def exercise_everything_async(client: mc.AsyncClient) -> None:
    """The async mirror of exercise_everything."""
    await client.templates.list()
    await client.templates.schema()
    await client.templates.validate("apiVersion: mandala/v1")
    await client.templates.publish("apiVersion: mandala/v1")
    await client.templates.get("acc-1", "devbox")
    await client.templates.get("acc-1", "devbox", version="1.0.0")
    await client.templates.retire("acc-1", "devbox", version="1.0.0")
    await client.templates.retire("acc-1", "devbox")
    await client.builds.start("apiVersion: mandala/v1")
    await client.builds.start("apiVersion: mandala/v1", no_reuse=True)
    await client.builds.list()
    await client.builds.list(allow_partial=True)
    await client.builds.get("bld-1")
    await client.builds.cancel("bld-1")
    await client.builds.progress("bld-1")
    await client.builds.wait("bld-1")
    async for _ in client.builds.events("bld-1"):
        break
    await client.sizes.list()
    await client.computers.list()
    await client.computers.get("vm-1")
    c = await client.computers.create(template="base")
    await client.computers.launch(template="base")
    await client.computers.create(
        name="dev",
        template="base",
        template_transfer="prepare-token",
        cpu=2,
        ram_mb=4096,
        disk_gb=40,
        resolution="1920x1080",
        start=False,
    )
    await client.computers.create(size="small")
    await client.computers.create(template="base", workspace_id="wsp-0123456789ab")
    # An end time, as a time and as hours from now.
    await client.computers.create(template="base", ends_at="2026-11-01T12:00:00Z")
    await client.computers.create(template="base", ends_in_hours=1.5)
    await client.computers.create(
        template="base",
        secrets=[
            {"secret_id": "csec-0123456789abcdef", "env": "API_TOKEN"},
            {"secret_id": "csec-0123456789abcde0", "file": "kubeconfig"},
        ],
    )
    # A browser proxy at create, with its bypass list (OPL-5144).
    await client.computers.create(
        template="base",
        browser_proxy={"server": "http://proxy.example.com:3128", "bypass": ["<local>"]},
    )
    # An egress proxy at create, with its credentials (OPL-5246).
    await client.computers.create(
        template="base",
        egress_proxy={
            "server": "https://proxy.example.com:3128",
            "credentials_secret_id": "csec-0123456789abcdef",
        },
    )
    async with client.computers.ephemeral(template="base"):
        pass
    await c.refresh()
    await c.wait_until_built()
    await c.wait_until_running()
    await c.wait_for_guest()
    await c.wait_for_desktop()
    await c.wait_for_secrets()
    await c.wait_for_browser_proxy()
    await c.wait_for_egress_proxy()
    await c.start()
    await c.start(resume_only=True)
    await c.stop()
    await c.stop(force=True)
    await c.suspend()
    await c.restart()
    await c.clone(name="copy")
    await c.rename("renamed")
    await c.move_to_workspace(WORKSPACE["id"])
    await c.move_to_workspace(None)
    await c.screenshot()
    await c.screenshot(width=320)
    await c.screenshot(fresh=True)
    await c.screenshot(region=(0, 0, 640, 400), scale=0.5, format="jpeg", quality=60)
    await c.screenshot_info(width=320)
    await c.screenshot(capture="0123456789abcdef", region=(0, 0, 640, 400))
    await c.move(1, 2)
    await c.click(1, 2)
    await c.right_click(1, 2)
    await c.middle_click(1, 2)
    await c.double_click(1, 2)
    await c.triple_click(1, 2)
    await c.click(1, 2, "shift")
    await c.click(1, 2, count=3, context=True)
    await c.click()
    await c.drag(9, 9, from_x=1, from_y=2)
    await c.mouse_down(1, 2)
    await c.mouse_up()
    await c.scroll(1, 2, direction="up")
    await c.scroll(1, 2, direction="right", modifiers=("shift",))
    await c.type("hi")
    await c.paste("Café")
    await c.paste("ls", shift=True)
    await c.input_batch(OPENAI_BATCH)
    await c.input_batch([{"type": "wait"}], context=True)
    await c.input_batch(
        [{"type": "wait"}],
        screenshot={"settle_ms": 0, "scale": 0.5, "format": "jpeg", "quality": 60},
    )
    await c.input_batch([{"type": "wait"}], screenshot={"width": 640})
    await c.key("ctrl", "c")
    await c.hold_key("shift", seconds=1)
    await c.wait(1)
    await c.cursor_position()
    await c.exec("true")
    await c.exec("true", retain_output={"max_bytes_per_stream": 64, "retention_seconds": 60})
    await c.retain_execution_output(EXECUTION_ID, max_bytes_per_stream=64, retention_seconds=60)
    await c.result(RESULT_ID)
    await c.result_output(RESULT_ID, stream="stdout", offset=0, limit=64)
    await c.delete_result(RESULT_ID)
    await c.results()
    await c.publish_artifact(
        "/tmp/a",
        expected_size=3,
        expected_sha256=artifact_manifest()["sha256"],
        execution_id=EXECUTION_ID,
        max_bytes=64,
        retention_seconds=60,
    )
    await c.artifact(ARTIFACT_ID)
    await c.download_artifact(ARTIFACT_ID, max_bytes=64)
    await c.delete_artifact(ARTIFACT_ID)
    await c.artifacts()
    await c.exec("true", cwd="/tmp", env={"CI": "1"})
    await c.exec("true", desktop=True)
    await c.open("https://example.com")
    job = await c.start_exec("sleep 60")
    await job.poll()
    await job.kill()
    await c.background_command(4242).poll()
    await c.execution("exec_0123456789abcdef0123456789abcdef")
    await c.execution_output(
        "exec_0123456789abcdef0123456789abcdef", stdout_offset=7, stderr_offset=13, limit=1024
    )
    await c.windows()
    await c.windows(include_all=True)
    await c.window_action("0x2600003", "focus")
    await c.window_action("0x2600003", "move", x=10, y=20)
    await c.window_action("0x2600003", "resize", width=800, height=600)

    await c.clipboard()
    await c.set_clipboard("on the clipboard")
    await c.resize(cpu=4, ram_mb=8192)
    await c.resize(disk_gb=64)
    await c.relocate(ram_mb=26000, cpu=2, disk_gb=64)
    await c.wait_for_move()
    await client.moves.list()
    await client.account.read()
    await client.account.closure()
    await client.account.cancel_closure()
    await client.account.policy()
    await client.account.update_policy(
        disable_agent=True, disable_snapshot_schedules=False, require_mfa=True
    )
    await client.account.audit_log.list()
    await client.account.audit_log.list(
        since="2026-12-01T00:00:00Z",
        until="2026-12-09",
        actor="dev@example.com",
        action="computer.*",
        target="vm-1",
        cursor="c1",
        limit=10,
    )
    await client.account.audit_log.export()
    await client.account.audit_log.export(
        since="2026-12-01",
        until="2026-12-09",
        actor="usr-1",
        action="api_key.revoked",
        target="key-1",
        cursor="c2",
        format="jsonl",
    )
    await client.usage.read()
    await client.usage.read(
        since=datetime(2026, 8, 1, tzinfo=timezone.utc), until="2026-08-22T00:00:00Z"
    )
    await client.credits.read()
    await client.credits.read(before=7, limit=10)
    await c.set_idle_suspend(15)
    await c.set_idle_suspend(None)
    await c.set_end_time(datetime(2026, 11, 1, 12, tzinfo=timezone.utc))
    await c.set_end_time(ends_in_hours=2)
    await c.set_end_time(None)
    await c.set_browser_proxy({"server": "socks5://127.0.0.1:1080"})
    await c.set_browser_proxy(None)
    await c.set_egress_proxy({"server": "socks5://proxy.example.com:1080"})
    await c.set_egress_proxy(None)
    await c.read_file("/home/user/out.txt")
    await c.read_text_file("/home/user/out.txt")
    await c.read_file_part("/home/user/out.txt", offset=0, length=1024)
    await c.read_file_part("/var/log/build.log", offset=-4096)
    await c.download_file("/home/user/out.txt", io.BytesIO())
    await c.write_file("/home/user/in.txt", b"hello")
    await c.write_file("/home/user/new.txt", b"hello", overwrite=False)
    await c.read_file("/home/user/out.txt", no_wake=True)
    await c.write_file("/home/user/in.txt", b"hello", no_wake=True)
    await c.list_directory("/home/user")
    await c.write_file_chunk(
        "/tmp/large", b"abc", upload_id="a" * 32, offset=0, size=3, overwrite=False, no_wake=True
    )
    await c.file_upload("/tmp/large", "a" * 32, no_wake=True)
    await c.cancel_file_upload("/tmp/large", "a" * 32, no_wake=True)
    await c.upload_file("/tmp/large", io.BytesIO(b"abc"), size=3)
    await c.signals()
    await c.signals("c-1", limit=10)
    await c.activities()
    await c.activities("chg-1", changes=True)
    await c.activity(ACTIVITY_ID)
    await c.activity_results(ACTIVITY_ID)
    await c.snapshot()
    await c.snapshot(memory=True, name="before-upgrade")
    await c.snapshots()
    await c.snapshots(include_unfinished=True, allow_partial=True)
    await c.snapshot_holdings()
    await c.schedule()
    await c.set_schedule(enabled=True, hour=4, tz="UTC")
    await c.clear_schedule()
    await c.agent("do the thing", model_key="sk-ant-test")
    await c.agent(
        "do the thing",
        model_key="sk-ant-test",
        system="be brief",
        max_steps=5,
        model="m",
        provider="anthropic",
    )
    await c.agent_once("do the thing", model_key="sk-ant-test")
    await c.agent("do the thing", max_cost_usd=0.5)
    async with aclosing(c.agent_stream("do the thing", model_key="sk-ant-test")) as events:
        async for _ in events:
            break
    await c.agent("do the thing", model_key="sk-ant-test", thread_id=THREAD_ID, store=True)
    await c.agent_once(
        "do the thing",
        model_key="sk-ant-test",
        store=False,
        messages=[{"role": "user", "content": "hi"}, {"role": "assistant", "content": "hello"}],
    )
    await c.start_agent_run(
        "do the thing",
        model_key="sk-ant-test",
        system="be brief",
        max_steps=5,
        model="m",
        provider="anthropic",
        max_cost_usd=0.5,
        thread_id=THREAD_ID,
    )
    run = await client.agent_runs.start(
        c.id, "do the thing", messages=[{"role": "user", "content": "hi"}]
    )
    await client.agent_runs.get(run.id)
    await client.agent_runs.list()
    await client.agent_runs.list(computer_id=c.id, status="completed", limit=5, before=RUN_ID)
    await client.agent_runs.wait(run)
    await client.agent_runs.cancel(run.id)
    sch = await client.agent_schedules.create(
        c.id,
        "0 9 * * *",
        "do the thing",
        timezone="UTC",
        model="claude-sonnet-5-5",
        provider="anthropic",
        max_steps=5,
        max_cost_usd=1,
        thread_id=THREAD_ID,
        name="nightly",
        paused=False,
    )
    await client.agent_schedules.update(
        sch.id,
        cron="0 10 * * *",
        prompt="do another thing",
        timezone="Europe/London",
        model="claude-opus-5-5",
        provider="anthropic",
        max_steps=6,
        max_cost_usd=2,
        thread_id=None,
        name=None,
        paused=True,
    )
    await client.agent_schedules.list()
    await client.agent_schedules.list(computer_id=c.id, limit=5, before=SCHEDULE_ID)
    await client.agent_schedules.get(sch.id)
    await client.agent_schedules.pause(sch.id)
    await client.agent_schedules.resume(sch.id)
    await client.agent_schedules.delete(sch.id)
    await client.agent_threads.list()
    await client.agent_threads.list(computer_id=c.id, limit=5, before=THREAD_ID)
    await client.agent_threads.get(THREAD_ID)
    await client.agent_threads.delete(THREAD_ID)
    await client.computers.list(allow_partial=True)
    await client.computers.list(state="deleted")
    await client.computers.list(workspace_id="wsp-0123456789ab")
    await client.computers.list(workspace_id="unassigned")
    await client.snapshots.list()
    await client.snapshots.list(include_unfinished=True, allow_partial=True)
    await client.snapshots.restore("snap-1")
    await client.snapshots.clone("snap-1", name="from-snap")
    await client.snapshots.clone("snap-1", memory=False, inherit_secrets=True)
    # See the sync exercise: the waiting delete is sent against an id the mock
    # does not list, and the other is the `wait=False` escape.
    await client.snapshots.delete("snap-2")
    await client.snapshots.delete("snap-1", wait=False)
    await client.snapshots.retention()
    await client.webhooks.list()
    await client.webhooks.create("https://ci.example.com/mandala")
    await client.webhooks.create(
        "https://ci.example.com/mandala",
        description="CI",
        events=["process.exited"],
        computers=["vm-1"],
        enabled=False,
    )
    await client.webhooks.get("whk-2b7d4c809f3c1a7e")
    await client.webhooks.update("whk-2b7d4c809f3c1a7e", enabled=True)
    await client.webhooks.update(
        "whk-2b7d4c809f3c1a7e",
        url="https://ci.example.com/other",
        description="",
        events=[],
        computers=[],
        enabled=False,
    )
    await client.webhooks.rotate("whk-2b7d4c809f3c1a7e")
    await client.webhooks.test("whk-2b7d4c809f3c1a7e")
    await client.webhooks.deliveries("whk-2b7d4c809f3c1a7e")
    await client.webhooks.deliveries(
        "whk-2b7d4c809f3c1a7e", before="whd-0123456789abcdef", limit=10, state="exhausted"
    )
    await client.webhooks.delete("whk-2b7d4c809f3c1a7e")
    await client.ssh_keys.list()
    await client.ssh_keys.add(SSH_KEY["public_key"])
    await client.ssh_keys.add(SSH_KEY["public_key"], name="laptop")
    issued_async = await client.ssh_keys.challenge()
    await client.ssh_keys.add(
        SSH_KEY["public_key"],
        challenge=issued_async.challenge,
        signature=SIGNATURE,
        replaces=None,
    )
    await client.ssh_keys.remove(SSH_KEY["id"])
    connection = await c.create_browser_connection(session_policy=mc.BrowserSessionPolicy())
    await c.renew_browser_connection(connection.id)
    await c.revoke_browser_connection(connection.id)
    await c.ssh_access()
    await c.set_ssh_access(True)
    await c.set_ssh_access(False)
    await c.guest_token_setting()
    await c.set_guest_token_enabled(True)
    await c.public_urls()
    served = await c.create_public_url(3000, label="cool-thing", access="private")
    await c.update_public_url(served.id, port=8000, access="public")
    await c.delete_public_url(served.id)
    await client.public_urls.list(c.id)
    served_by_id = await client.public_urls.create(c.id, 3000, label="cool-thing", access="private")
    await client.public_urls.update(c.id, served_by_id.id, port=8000, access="public")
    await client.public_urls.delete(c.id, served_by_id.id)
    gateway = {
        "secret_id": "csec-0123456789abcdef",
        "origin": "https://api.example.com",
        "path_prefix": "/repos/example",
        "methods": ["GET", "POST"],
        "auth_header": "x-api-key",
    }
    await c.credential_gateway_bindings()
    bound_api = await c.create_credential_gateway_binding(**gateway)
    await c.delete_credential_gateway_binding(bound_api.id)
    await client.credential_gateway.list(c.id)
    bound_by_id = await client.credential_gateway.create(c.id, **gateway)
    await client.credential_gateway.delete(c.id, bound_by_id.id)
    bound = await c.secrets()
    await c.set_secrets(
        [{"secret_id": "csec-0123456789abcdef", "env": "API_TOKEN"}], version=bound.version
    )
    await client.secrets.list()
    await client.secrets.list(workspace_id="ws-1")
    await client.secrets.get(SECRET["id"])
    await client.secrets.get(SECRET["id"], workspace_id="ws-1")
    await client.secrets.create("OPENAI_API_KEY", "sk-test")
    await client.secrets.create("OPENAI_API_KEY", "sk-test", workspace_id="ws-1")
    await client.secrets.replace(SECRET["id"], "sk-new", revision_id=SECRET["revision_id"])
    await client.secrets.replace(
        SECRET["id"], "sk-new", revision_id=SECRET["revision_id"], workspace_id="ws-1"
    )
    await client.secrets.set("OPENAI_API_KEY", "sk-new")
    await client.secrets.delete(SECRET["id"], revision_id=SECRET["revision_id"])
    await client.secrets.delete(
        SECRET["id"], revision_id=SECRET["revision_id"], workspace_id="ws-1"
    )
    await client.account.whoami()
    await client.api_keys.list()
    await client.api_keys.create()
    await client.api_keys.create(name="ci", workspace_id="wsp-1")
    await client.api_keys.create(expires_at="2026-11-01T12:00:00Z", computer_ids=["vm-1"])
    await client.api_keys.create(expires_in_hours=24)
    await client.api_keys.revoke(API_KEY["id"])
    await client.workspaces.list()
    await client.workspaces.get(WORKSPACE["id"])
    await client.workspaces.members(WORKSPACE["id"])
    await client.workspaces.create("acme-2")
    await client.workspaces.rename(WORKSPACE["id"], "acme-3")
    await client.workspaces.delete(WORKSPACE["id"])
    await client.operations.get(OPERATION["id"])
    await client.operations.list()
    await client.operations.list(computer_id="vm-1", limit=5, cursor="op_00000000000000000000000a")
    await client.operations.list(idempotency_key="create-7f3a")
    await client.operations.wait(OPERATION["id"])
    await c.delete(purge_snapshots=True, expect="fp-abc")
    await c.delete()


@respx.mock
def test_every_call_lands_on_an_allowlisted_route(client: mc.Client) -> None:
    route = respx.route(host="api.test").mock(side_effect=api_handler)
    exercise_everything(client)

    called = called_routes(route.calls)
    assert called, "no requests were made — the exercise is not exercising anything"
    assert called <= ALLOWED, (
        f"SDK calls routes the server does not expose: {sorted(called - ALLOWED)}"
    )


@respx.mock
async def test_async_every_call_lands_on_an_allowlisted_route(
    async_client: mc.AsyncClient,
) -> None:
    route = respx.route(host="api.test").mock(side_effect=api_handler)
    await exercise_everything_async(async_client)

    called = called_routes(route.calls)
    assert called, "no requests were made — the exercise is not exercising anything"
    assert called <= ALLOWED, (
        f"SDK calls routes the server does not expose: {sorted(called - ALLOWED)}"
    )


@respx.mock
async def test_both_clients_hit_exactly_the_same_routes(
    client: mc.Client, async_client: mc.AsyncClient
) -> None:
    """Same routes, not merely each-inside-the-allowlist.

    Either client silently dropping a call would still satisfy the allowlist
    check above; only comparing them to each other catches that.
    """
    sync_route = respx.route(host="api.test").mock(side_effect=api_handler)
    exercise_everything(client)
    sync_called = called_routes(sync_route.calls)

    respx.reset()
    async_route = respx.route(host="api.test").mock(side_effect=api_handler)
    await exercise_everything_async(async_client)
    async_called = called_routes(async_route.calls)

    assert sync_called == async_called


@respx.mock
def test_every_documented_parameter_is_sent_or_pinned_as_unsent(client: mc.Client) -> None:
    """The SDK sends every parameter the platform documents, or says why not.

    The route half of this file cannot see any of this: a call lands on the right
    route whether or not it carried the argument that made it worth making. The
    four the TypeScript SDK found missing this way — a forced stop, a fresh
    screenshot, an exec's environment and a snapshot's name — were each a call
    that worked and worked wrongly, which is the failure that does not announce
    itself.
    """
    route = respx.route(host="api.test").mock(side_effect=api_handler)
    exercise_everything(client)
    sent = sent_parameters(route.calls)

    unsent = {
        f"{name} on {where}"
        for where, names in PARAMETERS.items()
        for name in names - sent.get(where, set())
        if where not in UNIMPLEMENTED_WHERE and f"{where}  {name}" not in UNIMPLEMENTED_PARAMETERS
    }
    assert not unsent, (
        f"documented parameters this SDK never sends: {sorted(unsent)}. "
        "Send them, or pin them in UNIMPLEMENTED_PARAMETERS with the reason."
    )


@respx.mock
def test_no_parameter_pinned_as_unsent_is_sent(client: mc.Client) -> None:
    """A pin that says a parameter is never sent, beside a call that sends it,
    is a reason that stopped being true. The OpenAI batch is what made four of
    them false at once."""
    route = respx.route(host="api.test").mock(side_effect=api_handler)
    exercise_everything(client)
    sent = sent_parameters(route.calls)
    stale = {
        pin
        for pin in UNIMPLEMENTED_PARAMETERS
        if pin.split("  ")[1] in sent.get(pin.split("  ")[0], set())
    }
    assert not stale, f"pinned as unsent, and sent: {sorted(stale)}"


def test_every_unsent_parameter_pin_is_a_documented_parameter_of_a_called_route() -> None:
    """UNIMPLEMENTED_PARAMETERS holds only what its rule says it holds.

    A pin for a route in UNIMPLEMENTED is a second place to edit when the route
    gains a method, and one that goes stale silently when it does; a pin for a
    parameter the platform no longer documents is a gap nobody can close.
    """
    misplaced = sorted(
        pin for pin in UNIMPLEMENTED_PARAMETERS if pin.split("  ")[0] in UNIMPLEMENTED_WHERE
    )
    assert not misplaced, f"parameters of routes already in UNIMPLEMENTED: {misplaced}"
    stale = sorted(
        pin
        for pin in UNIMPLEMENTED_PARAMETERS
        if pin.split("  ")[1] not in PARAMETERS.get(pin.split("  ")[0], set())
    )
    assert not stale, f"pinned parameters the platform does not document: {stale}"


@respx.mock
def test_no_call_sends_a_parameter_the_platform_does_not_document(client: mc.Client) -> None:
    """The other direction, which is the one that fails silently in a user's hands.

    A query key or body field the platform has never heard of is ignored, and a
    request that is ignored in part looks exactly like one that worked. So a
    rename upstream shows up here as a parameter with no documentation rather
    than as a feature that quietly stopped happening.
    """
    route = respx.route(host="api.test").mock(side_effect=api_handler)
    exercise_everything(client)

    undocumented = {
        f"{name} on {where}"
        for where, names in sent_parameters(route.calls).items()
        for name in names - PARAMETERS.get(where, set())
    }
    assert not undocumented, (
        f"SDK sends parameters the platform does not take: {sorted(undocumented)}"
    )


@respx.mock
async def test_both_clients_send_exactly_the_same_parameters(
    client: mc.Client, async_client: mc.AsyncClient
) -> None:
    """Parity down to the arguments, not just the routes.

    The route comparison next door is satisfied by an async half that reaches the
    same endpoints having dropped a keyword on the way — which is the drift that
    actually happens, because a parameter is added to one half by the person who
    needed it.
    """
    sync_route = respx.route(host="api.test").mock(side_effect=api_handler)
    exercise_everything(client)
    sync_sent = sent_parameters(sync_route.calls)

    respx.reset()
    async_route = respx.route(host="api.test").mock(side_effect=api_handler)
    await exercise_everything_async(async_client)

    assert sync_sent == sent_parameters(async_route.calls)


@respx.mock
def test_the_unreached_part_of_the_surface_is_exactly_what_we_think(
    client: mc.Client,
) -> None:
    """The gap between the platform's surface and this SDK is the pinned one.

    Closing one of these means deleting its line from UNIMPLEMENTED, which is
    the point: the alternative is a set of routes nobody is tracking, on a
    surface whose whole design is that it is enumerable.
    """
    route = respx.route(host="api.test").mock(side_effect=api_handler)
    exercise_everything(client)

    assert ALLOWED - called_routes(route.calls) == UNIMPLEMENTED


@respx.mock
def test_every_public_method_is_named_in_the_exercise(client: mc.Client) -> None:
    """The claim the route check above cannot make.

    ``ALLOWED - called_routes(...) == UNIMPLEMENTED`` proves every route was
    reached by SOMETHING. It says nothing about a method that shares a route
    with one already exercised, and on this surface most of them do: three
    methods are `POST computers/:id/exec`, three are `POST computers/:id/agent`,
    and every mouse and keyboard call is `POST computers/:id/input`. Eight
    methods had gone missing that way by the time this was written (OPL-3900).

    The inventory is derived from the source, so closing this is adding the call
    rather than editing a list — and a method added tomorrow is in the inventory
    before anyone thinks about coverage.
    """
    respx.route(host="api.test").mock(side_effect=api_handler)
    surface = half(SURFACE, asynchronous=False)
    with record_named_calls(surface, [exercise_everything]) as named:
        exercise_everything(client)

    missed = names(surface) - named
    assert not missed, (
        f"public methods the exercise never calls: {sorted(missed)}. Add them to "
        "exercise_everything() — sharing a route with a method that IS called is "
        "not coverage."
    )


@respx.mock
async def test_every_public_async_method_is_named_in_the_exercise(
    async_client: mc.AsyncClient,
) -> None:
    """The same claim for the other half.

    Its own test rather than a parity comparison, and that is the point:
    ``test_both_clients_hit_exactly_the_same_routes`` is satisfied by two halves
    that are missing the same method, which is exactly how a method goes missing
    — it is added to one half and mirrored into the other, and forgotten in both
    exercises at once.
    """
    respx.route(host="api.test").mock(side_effect=api_handler)
    surface = half(SURFACE, asynchronous=True)
    with record_named_calls(surface, [exercise_everything_async]) as named:
        await exercise_everything_async(async_client)

    missed = names(surface) - named
    assert not missed, (
        f"public async methods the exercise never calls: {sorted(missed)}. "
        "Add them to exercise_everything_async()."
    )


def test_the_two_halves_offer_the_same_methods() -> None:
    """Parity read off the source, before either exercise runs.

    The route and parameter parity tests next door compare what the two halves
    DO, which cannot see a method the async side never grew — that half simply
    makes no call, and a call nobody makes matches a call nobody makes.
    """

    def paired(surface: dict[type, frozenset[str]]) -> set[str]:
        return {
            f"{cls.__name__.removeprefix('Async')}.{method}"
            for cls, methods in surface.items()
            for method in methods
        }

    assert paired(half(SURFACE, asynchronous=True)) == paired(half(SURFACE, asynchronous=False))


@respx.mock
def test_a_method_sharing_a_reached_route_is_caught(client: mc.Client) -> None:
    """The regression test for OPL-3900, on a real pair rather than a mock one.

    ``Computer.open`` is sugar over ``Computer.exec``: same route, same verb,
    different method. So the two exercises below reach an IDENTICAL set of
    routes, and every route-shaped check in this file is equally happy with
    both — which is the hole. Only the inventory tells them apart.

    Without this, the new assertion above would be as unfalsifiable as the one
    it was written to shore up.
    """
    surface = half(SURFACE, asynchronous=False)

    def forgot_open(c: mc.Computer) -> None:
        c.exec("true")

    def called_open(c: mc.Computer) -> None:
        c.exec("true")
        c.open("https://example.com")

    route = respx.route(host="api.test").mock(side_effect=api_handler)
    with record_named_calls(surface, [forgot_open]) as forgetful:
        forgot_open(client.computers.get("vm-1"))
    forgetful_routes = called_routes(route.calls)

    respx.reset()
    route = respx.route(host="api.test").mock(side_effect=api_handler)
    with record_named_calls(surface, [called_open]) as complete:
        called_open(client.computers.get("vm-1"))

    assert called_routes(route.calls) == forgetful_routes, (
        "the two exercises must reach the same routes, or this proves nothing "
        "about a method that shares one"
    )
    assert "Computer.open" in names(surface)
    assert "Computer.open" not in forgetful
    assert "Computer.open" in complete


def test_pattern_for_treats_ids_as_ids() -> None:
    assert pattern_for("/computers/vm-1/start") == "computers/:id/start"
    assert pattern_for("/snapshots/snap-1/clone") == "snapshots/:id/clone"
    assert pattern_for("/computers/vm-1/snapshots") == "computers/:id/snapshots"
    # A computer whose id looks like a route segment is still an id.
    assert pattern_for("/computers/audit") == "computers/:id"
    # Every collection whose next segment is an id, including the ones this
    # client does not call yet: a mirrored route that cannot be matched is one
    # the first call to it would report as off the table.
    assert pattern_for("/builds/bld-1/events") == "builds/:id/events"
    assert pattern_for("/webhooks/whk-1/deliveries") == "webhooks/:id/deliveries"
    assert pattern_for("/ssh-keys/key-1") == "ssh-keys/:id"


def test_the_mirror_is_in_step_with_the_platform() -> None:
    """The drift check, run by the suite rather than only by hand.

    `scripts/check_surface.py` is what compares ALLOWED against the platform's
    own route table, and until this test existed nothing ran it — it was a line in
    the README, which is a thing somebody has to remember. That is the exact
    failure it was written for: the routes it would have caught went missing
    because no one thought to look.

    Skipped rather than failed where the platform is not checked out, which is
    the ordinary case on this repository and in its CI. Where it earns its keep
    is on a machine with both — which is every machine this file gets edited on.
    """
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
    import check_surface

    platform = check_surface.platform_repo()
    if platform is None:
        pytest.skip("platform repo not checked out; set MANDALA_PLATFORM_REPO to compare")

    # Recognition is identity now (OPL-3901), so a checkout can be the platform
    # and still be missing the manifest this reads, or hold one this cannot
    # compare: that is the state the script reports at exit 1, and it fails here
    # with the same sentence rather than reading through it.
    try:
        manifest = check_surface.read_manifest(platform)
    except check_surface.ManifestError as error:
        pytest.fail(str(error))

    # Compared as sets rather than through main(), so a drift prints as the
    # routes that differ instead of as a non-zero exit code.
    assert check_surface.routes(manifest) == ALLOWED
    # And the same for what each of them takes. `Range` on the download is the
    # reason this half exists: a whole feature, on a route the line above was
    # already satisfied by.
    assert check_surface.parameter_drift(check_surface.parameters(manifest), PARAMETERS) == []
    # And the mirrored NUMBERS, which drift the same way and were the half this
    # test imported without ever calling: MAX_CLIPBOARD_BYTES can diverge from
    # the platform's clipboard limit through a green run of this suite.
    assert check_surface.constant_drift(manifest) == []


def test_allowlist_excludes_the_daemons_internal_routes() -> None:
    """The ops endpoints are not tenant API and never should be.

    The previous test proves the SDK stays inside ALLOWED; this proves ALLOWED
    itself stays honest, so widening it later is a deliberate act rather than a
    quiet one.

    ``retention`` WAS in this set and came out of it deliberately (OPL-3767,
    OPL-3783), which is the act this test exists to force. Two things had to be
    true first. The platform put ``GET retention`` on its public allowlist — so
    the READ is tenant API now, answered from the plan catalogue by the control
    plane rather than forwarded to a daemon at all. And the reason recorded here
    for withholding it was wrong besides: ``PUT /retention`` *is* owner-scoped,
    it sets the calling tenant's own policy. What keeps the WRITE off every
    surface is that the plan owns retention, so a tenant setting its own would
    be granting itself history it has not paid for — a different argument, and
    one a head-segment check cannot enforce, since it cannot tell a GET from a
    PUT. The test below is what holds that line.
    """
    internal = {"audit", "host", "fleet"}
    reachable = {pattern.split("/")[0] for _, pattern in ALLOWED}
    assert not (reachable & internal)


def test_retention_is_reachable_only_to_read() -> None:
    """What the head-segment check above can no longer say.

    The plan owns the window, so a write to it is a tenant granting itself a
    longer history than it pays for. The platform refuses one on both its
    surfaces; this is the mirror of that refusal, so a PUT could not be added to
    ALLOWED without deleting a test.
    """
    assert {method for method, pattern in ALLOWED if pattern == "retention"} == {"GET"}


def test_execution_path_placeholder_stays_at_the_identity_position() -> None:
    assert (
        pattern_for("/computers/vm-1/executions/exec_" + "a" * 32)
        == "computers/:id/executions/:executionId"
    )
    assert (
        pattern_for("/computers/vm-1/executions/exec_" + "a" * 32 + "/output")
        == "computers/:id/executions/:executionId/output"
    )
    assert pattern_for("/computers/executions/start") == "computers/:id/start"


def test_retained_path_placeholders_do_not_hide_literal_segments() -> None:
    assert (
        pattern_for(f"/computers/vm-1/results/{RESULT_ID}/output")
        == "computers/:id/results/:resultId/output"
    )
    assert (
        pattern_for(f"/computers/vm-1/artifacts/{ARTIFACT_ID}/download")
        == "computers/:id/artifacts/:artifactId/download"
    )
    assert pattern_for("/computers/results/start") == "computers/:id/start"
    assert pattern_for("/computers/artifacts/start") == "computers/:id/start"
    # A public URL's id is an id at its own position only (platform OPL-3753).
    assert pattern_for("/computers/vm-1/public-urls") == "computers/:id/public-urls"
    assert (
        pattern_for("/computers/vm-1/public-urls/pu-0123456789abcdef")
        == "computers/:id/public-urls/:urlId"
    )
    assert pattern_for("/computers/public-urls/start") == "computers/:id/start"
    # A credential gateway binding's id likewise.
    assert pattern_for("/computers/vm-1/credential-gateway") == "computers/:id/credential-gateway"
    assert (
        pattern_for("/computers/vm-1/credential-gateway/cgw-0123456789abcdef01234567")
        == "computers/:id/credential-gateway/:binding"
    )
    # An activity id is an id now that the SDK reaches the route (OPL-5026),
    # and `results` after it stays the literal the platform's pattern has.
    assert (
        pattern_for("/computers/vm-1/activities/act-1/results")
        == "computers/:id/activities/:activity/results"
    )
    # The account store's id is at position 1; a computer's bindings route is
    # a literal `secrets` at position 2 and must not become an id.
    assert pattern_for("/secrets/csec-1") == "secrets/:id"
    assert pattern_for("/computers/vm-1/secrets") == "computers/:id/secrets"


def test_agent_ids_are_ids_at_their_own_position_only() -> None:
    """A thread's and a run's id are the second segment under `agent` (OPL-6084),
    and `cancel` after a run's id stays the literal the platform's pattern has.
    The two collections themselves, and a computer's `agent/runs`, are not ids."""
    assert pattern_for("/agent/threads") == "agent/threads"
    assert pattern_for(f"/agent/threads/{THREAD_ID}") == "agent/threads/:thread"
    assert pattern_for("/agent/runs") == "agent/runs"
    assert pattern_for(f"/agent/runs/{RUN_ID}") == "agent/runs/:run"
    assert pattern_for(f"/agent/runs/{RUN_ID}/cancel") == "agent/runs/:run/cancel"
    assert pattern_for("/computers/vm-1/agent/runs") == "computers/:id/agent/runs"
