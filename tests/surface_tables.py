"""The platform surface mirrors, kept free of test-runner imports.

``scripts/check_surface.py`` compares these against the real tables upstream.
They used to live in ``tests/test_surface.py``, which imports pytest, httpx and
respx at module level — so the comparison path, the one that does real work,
could not run without the test extra. The test still owns UNIMPLEMENTED and the
exercise; this module is just the tables.
"""

from __future__ import annotations

# (method, pattern) with ids replaced by ":id" — mirrors the platform's v1 route table.
ALLOWED = {
    # The credential gateway: a secret added to one computer's calls to one
    # HTTPS API, listed, made and revoked by the computer's id.
    ("GET", "computers/:id/credential-gateway"),
    ("POST", "computers/:id/credential-gateway"),
    ("DELETE", "computers/:id/credential-gateway/:binding"),
    # Guest identity tokens (OPL-6715): whether programs on a computer may
    # fetch a short-lived token for it, and the owner's switch.
    ("GET", "computers/:id/guest-token"),
    ("PUT", "computers/:id/guest-token"),
    ("GET", "templates"),
    # The template document format (platform OPL-3568): the published JSON
    # Schema, and a check of a document against it that stores nothing.
    ("GET", "templates/schema"),
    ("POST", "templates/validate"),
    # The store (platform OPL-3789, OPL-3830): publish a document under a ref of
    # your own, read one back, retire one.
    ("POST", "templates"),
    ("GET", "templates/:namespace/:name"),
    ("DELETE", "templates/:namespace/:name"),
    # Compiling a document into an image (platform OPL-3791, OPL-3794). The job,
    # its record, and the two halves of watching it — a poll and a stream.
    ("POST", "builds"),
    ("GET", "builds"),
    ("GET", "builds/:id"),
    ("POST", "builds/:id/cancel"),
    ("GET", "builds/:id/progress"),
    ("GET", "builds/:id/events"),
    ("GET", "sizes"),
    ("GET", "account"),
    ("GET", "account/policy"),
    ("PATCH", "account/policy"),
    ("GET", "account/audit"),
    ("GET", "account/audit/export"),
    ("GET", "account/closure"),
    ("POST", "account/closure/cancel"),
    ("GET", "computers"),
    ("POST", "computers"),
    ("GET", "computers/:id"),
    ("PATCH", "computers/:id"),
    ("PUT", "computers/:id/workspace"),
    # Public URLs (platform OPL-3753).
    ("GET", "computers/:id/public-urls"),
    ("POST", "computers/:id/public-urls"),
    ("PATCH", "computers/:id/public-urls/:urlId"),
    ("DELETE", "computers/:id/public-urls/:urlId"),
    ("DELETE", "computers/:id"),
    ("POST", "computers/:id/start"),
    ("POST", "computers/:id/stop"),
    ("POST", "computers/:id/suspend"),
    ("POST", "computers/:id/restart"),
    ("POST", "computers/:id/clone"),
    # Taking up the offer a refused resize makes, and reading how it went.
    # `moves` is a collection rather than `computers/:id/move`, which is the
    # platform's decision: a per-computer read could not tell a computer with no
    # move from an id that does not exist.
    ("POST", "computers/:id/move"),
    ("GET", "moves"),
    ("GET", "computers/:id/screenshot"),
    ("POST", "computers/:id/input"),
    ("POST", "computers/:id/exec"),
    ("POST", "computers/:id/browser-connections"),
    ("DELETE", "computers/:id/browser-connections/:connection"),
    ("POST", "computers/:id/browser-connections/:connection/renew"),
    ("GET", "computers/:id/exec/:pid"),
    ("DELETE", "computers/:id/exec/:pid"),
    ("GET", "computers/:id/executions/:executionId"),
    ("GET", "computers/:id/executions/:executionId/output"),
    ("POST", "computers/:id/executions/:executionId/retained-output"),
    ("GET", "computers/:id/results"),
    ("GET", "computers/:id/results/:resultId"),
    ("GET", "computers/:id/results/:resultId/output"),
    ("DELETE", "computers/:id/results/:resultId"),
    ("GET", "computers/:id/artifacts"),
    ("POST", "computers/:id/artifacts"),
    ("GET", "computers/:id/artifacts/:artifactId"),
    ("GET", "computers/:id/artifacts/:artifactId/download"),
    ("DELETE", "computers/:id/artifacts/:artifactId"),
    ("GET", "computers/:id/activities"),
    ("GET", "computers/:id/activities/:activity"),
    ("GET", "computers/:id/activities/:activity/results"),
    ("GET", "computers/:id/signals"),
    ("GET", "computers/:id/windows"),
    ("POST", "computers/:id/windows/:window"),
    # The desktop's clipboard (platform OPL-3743, OPL-3768). Session-only for
    # its first month; on v1 since the shape settled by not moving.
    ("GET", "computers/:id/clipboard"),
    ("PUT", "computers/:id/clipboard"),
    ("GET", "snapshots"),
    ("GET", "computers/:id/snapshots"),
    ("POST", "computers/:id/snapshots"),
    ("POST", "snapshots/:id/restore"),
    ("POST", "snapshots/:id/clone"),
    ("DELETE", "snapshots/:id"),
    ("GET", "computers/:id/schedule"),
    ("PUT", "computers/:id/schedule"),
    ("DELETE", "computers/:id/schedule"),
    ("PUT", "computers/:id/files"),
    ("GET", "computers/:id/files"),
    ("GET", "computers/:id/files/list"),
    ("PUT", "computers/:id/files/uploads"),
    ("GET", "computers/:id/files/uploads"),
    ("DELETE", "computers/:id/files/uploads"),
    ("POST", "computers/:id/agent"),
    # What the account has used. Account-scoped like `moves`, and for a related
    # reason: the figures include computers that have since been deleted, which
    # is precisely the line an unexplained invoice is about.
    ("GET", "usage"),
    ("GET", "credits"),
    # How long the automatic snapshots a schedule takes are kept. Account-scoped
    # like `usage` and `moves`, and read-only on every surface: the plan owns
    # retention.
    ("GET", "retention"),
    # Account webhooks (platform OPL-3923, OPL-4300): eight local routes, all
    # answered by the control plane. A subscription is control-plane data the
    # way a template in the store is, so there is no daemon behind any of them.
    # The secret is answered by exactly two — the create and the rotate — and
    # never by a read.
    ("GET", "webhooks"),
    ("POST", "webhooks"),
    ("GET", "webhooks/:id"),
    ("PATCH", "webhooks/:id"),
    ("DELETE", "webhooks/:id"),
    ("POST", "webhooks/:id/rotate"),
    ("POST", "webhooks/:id/test"),
    ("GET", "webhooks/:id/deliveries"),
    # SSH access: the caller's own public keys, which belong to the person
    # rather than the account, and whether SSH is on for one computer.
    ("GET", "ssh-keys"),
    ("POST", "ssh-keys"),
    ("POST", "ssh-keys/challenge"),
    ("DELETE", "ssh-keys/:id"),
    ("GET", "computers/:id/ssh"),
    ("PUT", "computers/:id/ssh"),
    # A computer's secret bindings, read and replaced whole (OPL-4963).
    ("GET", "computers/:id/secrets"),
    ("PUT", "computers/:id/secrets"),
    # The account's secret store (OPL-4984).
    ("GET", "secrets"),
    ("POST", "secrets"),
    ("GET", "secrets/:id"),
    ("PUT", "secrets/:id"),
    ("DELETE", "secrets/:id"),
    # The account's workspaces (OPL-5057), and their create, rename and
    # delete (OPL-5473).
    ("GET", "workspaces"),
    ("POST", "workspaces"),
    ("GET", "workspaces/:id"),
    ("PATCH", "workspaces/:id"),
    ("DELETE", "workspaces/:id"),
    ("GET", "workspaces/:id/members"),
    # Who the credential is, and the holder's own API keys (OPL-5053).
    ("GET", "whoami"),
    ("GET", "api-keys"),
    ("POST", "api-keys"),
    ("DELETE", "api-keys/:id"),
    # Lifecycle operations, read only (OPL-5055).
    ("GET", "operations"),
    ("GET", "operations/:id"),
    # Reachable, and not reached from here — see UNIMPLEMENTED.
    ("POST", "chat/completions"),
    # Agent threads and background runs (OPL-6084).
    ("GET", "agent/threads"),
    ("GET", "agent/threads/:thread"),
    ("DELETE", "agent/threads/:thread"),
    ("POST", "computers/:id/agent/runs"),
    ("GET", "agent/runs"),
    ("GET", "agent/runs/:run"),
    ("POST", "agent/runs/:run/cancel"),
    # Agent schedules: background runs started on a timetable.
    ("POST", "computers/:id/agent/schedules"),
    ("GET", "agent/schedules"),
    ("GET", "agent/schedules/:schedule"),
    ("PATCH", "agent/schedules/:schedule"),
    ("DELETE", "agent/schedules/:schedule"),
}

# Every query, header and body field the platform documents, by route —
# mirroring the platform's API reference as ALLOWED mirrors its route
# table.
#
# Its own table because the route table could not see the thing that made it
# necessary. `Range` on `GET computers/:id/files` is what lets a file larger
# than one request moves come off a computer at all, and it arrived on a route
# this mirror already listed — so every check here stayed green while the whole
# feature was missing. A parameter is not a smaller kind of surface: `force` on
# a stop, `fresh` on a screenshot and `env` on an exec are each the difference
# between a call that works and a call that works wrongly and says nothing.
PARAMETERS: dict[str, set[str]] = {
    "GET computers/:id/credential-gateway": set(),
    "DELETE computers/:id/credential-gateway/:binding": set(),
    "GET computers/:id/guest-token": set(),
    "PUT computers/:id/guest-token": {"body:enabled"},
    "POST computers/:id/credential-gateway": {
        "body:auth_header",
        "body:methods",
        "body:origin",
        "body:path_prefix",
        "body:secret_id",
    },
    "POST computers/:id/browser-connections": {
        "body:lifecycle_version",
        "body:lease_seconds",
        "body:max_duration_seconds",
    },
    "POST computers/:id/browser-connections/:connection/renew": set(),
    "DELETE computers/:id/browser-connections/:connection": set(),
    "GET templates": set(),
    # Neither takes a query parameter or a header. The validate route's body is
    # the document itself, raw rather than a JSON envelope with named fields —
    # so it contributes nothing here, the same way the file upload's does not.
    "GET templates/schema": set(),
    "POST templates/validate": set(),
    # The publish and the build take their document the same way, raw, so they
    # contribute no body fields either.
    "POST templates": set(),
    # `version` on both halves of the ref route, and the two mean different
    # things by omission: the newest on a read, every version on a retire. An
    # EMPTY one is refused by this SDK before it is sent — see
    # `_api.template_version_params`, and the platform defect it exists to be on
    # the right side of.
    "GET templates/:namespace/:name": {"query:version"},
    "DELETE templates/:namespace/:name": {"query:version"},
    "POST builds": {"query:no_reuse"},
    # The third fan-out listing, and the last to be able to say so: the platform
    # has answered 503 on this route since it started merging across the fleet,
    # and only documented the way out of it in OPL-3840.
    "GET builds": {"query:allow_partial"},
    "GET builds/:id": set(),
    "POST builds/:id/cancel": set(),
    "GET builds/:id/progress": set(),
    "GET builds/:id/events": set(),
    "GET sizes": set(),
    "GET account": set(),
    "GET account/policy": set(),
    "PATCH account/policy": {
        "body:disable_agent",
        "body:disable_snapshot_schedules",
        "body:require_mfa",
    },
    "GET account/audit": {
        "query:action",
        "query:actor",
        "query:cursor",
        "query:from",
        "query:limit",
        "query:target",
        "query:to",
    },
    "GET account/audit/export": {
        "query:action",
        "query:actor",
        "query:cursor",
        "query:format",
        "query:from",
        "query:target",
        "query:to",
    },
    "GET account/closure": set(),
    "POST account/closure/cancel": set(),
    # `state` is the control plane's own record of whether a computer exists,
    # not a question any one hypervisor could answer — it is read here and
    # stripped before the forward, on the same footing as `allow_partial`. It is
    # also the only way the two terminal states are ever listed.
    "GET computers": {"query:allow_partial", "query:state", "query:workspace_id"},
    "POST computers": {
        "body:name",
        "body:size",
        "body:template",
        "body:template_transfer",
        "body:cpu",
        "body:ram_mb",
        "body:disk_gb",
        "body:resolution",
        "body:start",
        "body:secrets",
        "body:browser_proxy",
        "body:egress_proxy",
        "body:workspace_id",
        # A one-shot stop at a set time, as a time or as hours from now.
        "body:ends_at",
        "body:ends_in_hours",
        # Every lifecycle call carries one (platform OPL-5127).
        "header:Idempotency-Key",
    },
    "GET computers/:id": set(),
    "PUT computers/:id/workspace": {"body:workspace_id"},
    # Public URLs (platform OPL-3753).
    "GET computers/:id/public-urls": set(),
    "POST computers/:id/public-urls": {"body:port", "body:label", "body:access"},
    "PATCH computers/:id/public-urls/:urlId": {"body:port", "body:access"},
    "DELETE computers/:id/public-urls/:urlId": set(),
    "PATCH computers/:id": {
        "body:name",
        "body:cpu",
        "body:ram_mb",
        "body:disk_gb",
        "body:idle_suspend_min",
        "body:ends_at",
        "body:ends_in_hours",
        "body:browser_proxy",
        "body:egress_proxy",
        "header:Idempotency-Key",
    },
    "DELETE computers/:id": {"query:snapshots", "query:expect", "header:Idempotency-Key"},
    "POST computers/:id/start": {"query:resume_only", "header:Idempotency-Key"},
    "POST computers/:id/stop": {"query:force", "header:Idempotency-Key"},
    "POST computers/:id/suspend": {"header:Idempotency-Key"},
    "POST computers/:id/restart": {"header:Idempotency-Key"},
    "POST computers/:id/clone": {"body:name", "header:Idempotency-Key"},
    # The sizing group and nothing else. The platform reads only these three off
    # a move body and ignores the rest, so a name sent here would be dropped in
    # silence — which is why relocate() has no room for one.
    "POST computers/:id/move": {
        "body:cpu",
        "body:ram_mb",
        "body:disk_gb",
        "header:Idempotency-Key",
    },
    "GET moves": set(),
    # Computer use.
    "GET computers/:id/screenshot": {
        "query:w",
        "query:fresh",
        "query:format",
        "query:quality",
        "query:region",
        "query:scale",
        "query:capture",
    },
    "POST computers/:id/input": {
        "body:type",
        "body:path",
        "body:scroll_x",
        "body:scroll_y",
        "body:action",
        "body:x",
        "body:y",
        "body:coordinate",
        "body:start_coordinate",
        "body:text",
        "body:key",
        "body:keys",
        "body:button",
        "body:scroll_direction",
        "body:amount",
        "body:scroll_amount",
        "body:duration",
        # A click's repeat count and the post-action window context (OPL-5472).
        "body:count",
        "query:context",
        # The screen after a batch, in its answer (OPL-7059).
        "query:screenshot",
        "query:settle_ms",
        "query:w",
        "query:scale",
        "query:format",
        "query:quality",
    },
    "POST computers/:id/exec": {
        "body:command",
        "body:session",
        "body:timeout_s",
        "body:background",
        "body:retain_output",
        "body:cwd",
        "body:env",
    },
    "GET computers/:id/exec/:pid": set(),
    "DELETE computers/:id/exec/:pid": set(),
    "GET computers/:id/executions/:executionId": set(),
    "GET computers/:id/activities": {"query:cursor", "query:changes"},
    "GET computers/:id/activities/:activity": set(),
    "GET computers/:id/activities/:activity/results": set(),
    "GET computers/:id/signals": {"query:since", "query:limit"},
    "GET computers/:id/executions/:executionId/output": {
        "query:stdout_offset",
        "query:stderr_offset",
        "query:limit",
    },
    "GET computers/:id/windows": {"query:include"},
    "POST computers/:id/executions/:executionId/retained-output": {
        "body:max_bytes_per_stream",
        "body:retention_seconds",
    },
    "GET computers/:id/results": set(),
    "GET computers/:id/results/:resultId": set(),
    "GET computers/:id/results/:resultId/output": {"query:stream", "query:offset", "query:limit"},
    "DELETE computers/:id/results/:resultId": set(),
    "GET computers/:id/artifacts": set(),
    "POST computers/:id/artifacts": {
        "body:path",
        "body:expected_size",
        "body:expected_sha256",
        "body:execution_id",
        "body:max_bytes",
        "body:retention_seconds",
    },
    "GET computers/:id/artifacts/:artifactId": set(),
    "GET computers/:id/artifacts/:artifactId/download": set(),
    "DELETE computers/:id/artifacts/:artifactId": set(),
    "POST computers/:id/windows/:window": {
        "body:action",
        "body:x",
        "body:y",
        "body:width",
        "body:height",
    },
    "GET computers/:id/clipboard": set(),
    "PUT computers/:id/clipboard": {"body:text"},
    "POST computers/:id/agent": {
        "body:max_cost_usd",
        "header:X-Model-Key",
        "body:prompt",
        "body:system",
        "body:max_steps",
        "body:model",
        "body:provider",
        "body:stream",
        "body:thread_id",
        "body:store",
        "body:messages",
    },
    "POST chat/completions": {
        "header:X-Model-Key",
        "body:computer_id",
        "body:messages",
        "body:model",
        "body:provider",
        "body:max_steps",
        "body:stream",
        "body:thread_id",
        "body:store",
    },
    "GET agent/threads": {"query:computer_id", "query:limit", "query:before"},
    "GET agent/threads/:thread": set(),
    "DELETE agent/threads/:thread": set(),
    "POST computers/:id/agent/runs": {
        "header:X-Model-Key",
        "body:prompt",
        "body:system",
        "body:max_cost_usd",
        "body:max_steps",
        "body:model",
        "body:provider",
        "body:thread_id",
        "body:store",
        "body:messages",
    },
    "GET agent/runs": {"query:computer_id", "query:status", "query:limit", "query:before"},
    "GET agent/runs/:run": set(),
    "POST agent/runs/:run/cancel": set(),
    "POST computers/:id/agent/schedules": {
        "body:cron",
        "body:max_cost_usd",
        "body:max_steps",
        "body:model",
        "body:name",
        "body:paused",
        "body:prompt",
        "body:provider",
        "body:thread_id",
        "body:timezone",
    },
    "GET agent/schedules": {"query:before", "query:computer_id", "query:limit"},
    "GET agent/schedules/:schedule": set(),
    "PATCH agent/schedules/:schedule": {
        "body:cron",
        "body:max_cost_usd",
        "body:max_steps",
        "body:model",
        "body:name",
        "body:paused",
        "body:prompt",
        "body:provider",
        "body:thread_id",
        "body:timezone",
    },
    "DELETE agent/schedules/:schedule": set(),
    # An upload's body is the file itself, raw — there are no named fields to
    # mirror. A download's `Range` is the one header a *caller* sets that
    # reaches the daemon; see `Computer.read_file_part`.
    "PUT computers/:id/files": {"query:path", "query:no_wake", "query:overwrite"},
    "GET computers/:id/files": {"query:path", "query:no_wake", "header:Range"},
    "GET computers/:id/files/list": {"query:path"},
    "PUT computers/:id/files/uploads": {
        "query:upload_id",
        "query:overwrite",
        "query:size",
        "query:offset",
        "query:no_wake",
        "query:path",
    },
    "GET computers/:id/files/uploads": {"query:upload_id", "query:path", "query:no_wake"},
    "DELETE computers/:id/files/uploads": {"query:upload_id", "query:path", "query:no_wake"},
    "GET snapshots": {"query:allow_partial", "query:include"},
    "GET computers/:id/snapshots": set(),
    "POST computers/:id/snapshots": {"body:name", "body:memory"},
    # `Prefer: respond-async` asks for the early 202 (OPL-6761).
    "POST snapshots/:id/restore": {"header:Idempotency-Key", "header:Prefer"},
    "POST snapshots/:id/clone": {
        "body:name",
        "body:memory",
        "body:inherit_secrets",
        "header:Idempotency-Key",
    },
    "DELETE snapshots/:id": set(),
    "GET computers/:id/schedule": set(),
    "PUT computers/:id/schedule": {"body:enabled", "body:hour", "body:minute", "body:tz"},
    "DELETE computers/:id/schedule": set(),
    # Both bounds, and both optional: with neither, the platform answers over the
    # account's current billing period. Sent as `from`/`to` — the SDK spells them
    # `since`/`until` because `from` is a keyword.
    "GET usage": {"query:from", "query:to"},
    "GET credits": {"query:before", "query:limit"},
    "GET retention": set(),
    # The same five fields on the create and the update. The update sends only
    # the ones a caller named, so the exercise names every one of them at least
    # once — a field only ever omitted would read here as never sent.
    "GET webhooks": set(),
    "POST webhooks": {
        "body:url",
        "body:description",
        "body:events",
        "body:computers",
        "body:enabled",
    },
    "GET webhooks/:id": set(),
    "PATCH webhooks/:id": {
        "body:url",
        "body:description",
        "body:events",
        "body:computers",
        "body:enabled",
    },
    "DELETE webhooks/:id": set(),
    "POST webhooks/:id/rotate": set(),
    "POST webhooks/:id/test": set(),
    "GET webhooks/:id/deliveries": {"query:before", "query:limit", "query:state"},
    # A key is one OpenSSH public key line; `name` is optional.
    "GET ssh-keys": set(),
    "POST ssh-keys": {
        "body:public_key",
        "body:name",
        "body:challenge",
        "body:signature",
        "body:replaces",
    },
    "POST ssh-keys/challenge": set(),
    "DELETE ssh-keys/:id": set(),
    "GET computers/:id/ssh": set(),
    "PUT computers/:id/ssh": {"body:enabled"},
    # The replace takes the whole list and the version it was read at.
    "GET computers/:id/secrets": set(),
    "PUT computers/:id/secrets": {"body:secrets", "body:version"},
    # The account's secret store (OPL-4984).
    "GET secrets": {"query:workspace_id"},
    "POST secrets": {"body:name", "body:value", "body:workspace_id"},
    "GET secrets/:id": {"query:workspace_id"},
    "PUT secrets/:id": {"body:revision_id", "body:value", "body:workspace_id"},
    "DELETE secrets/:id": {"query:revision_id", "query:workspace_id"},
    # The account's workspaces (OPL-5057). The reads take no parameter; the
    # create and the rename take a name (OPL-5473).
    "GET workspaces": set(),
    "POST workspaces": {"body:name"},
    "GET workspaces/:id": set(),
    "PATCH workspaces/:id": {"body:name"},
    "DELETE workspaces/:id": set(),
    "GET workspaces/:id/members": set(),
    # Who the credential is, and the holder's own API keys (OPL-5053).
    "GET whoami": set(),
    "GET api-keys": set(),
    "POST api-keys": {
        "body:manage_keys",
        "body:name",
        "body:workspace_id",
        "body:expires_at",
        "body:expires_in_hours",
        "body:computer_ids",
    },
    "DELETE api-keys/:id": set(),
    # Lifecycle operations, read only (OPL-5055).
    "GET operations": {"query:computer_id", "query:cursor", "query:limit", "query:idempotency_key"},
    "GET operations/:id": set(),
}
