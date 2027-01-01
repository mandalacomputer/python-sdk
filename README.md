# Mandala Computer Python SDK

Python SDK for [Mandala Computer](https://mandala.computer) — cloud desktops for
AI agents.

> **Status: alpha.** The API surface is settling; expect breaking changes
> before 1.0.

Runtime and individual exec calls do not add a charge to the monthly subscription.
Running computers consume running capacity; AI-credit usage is charged separately.

## Install

```sh
pip install mandala-computer
```

Python 3.10 or newer. The install also puts a `mandala-py` command on your
PATH — see [The `mandala-py` CLI](#the-mandala-py-cli). The full `mandala` CLI,
with `login`, is the npm package's.

If that command answers `error: externally-managed-environment`, nothing is
wrong: the Python you are asking is managed by something else — Homebrew on a
Mac, the distribution's package manager on Linux — and refuses to install into
itself ([PEP 668](https://peps.python.org/pep-0668/)). Install into a virtual
environment instead:

```sh
python3 -m venv .venv
source .venv/bin/activate   # fish: source .venv/bin/activate.fish
pip install mandala-computer
```

For the `mandala-py` command on your PATH rather than the library in a project,
let a tool manager own the environment:

```sh
pipx install mandala-computer   # or: uv tool install mandala-computer
```

Do not reach for `--break-system-packages`. It does what it says to the Python
the rest of your system is depending on.

## Use

Authenticate once with the **TypeScript CLI** and both Python clients can read
its saved profile:

```sh
npx -y mandala-computer login --profile Work --workspace Research
```

The npm package supplies `mandala login`; the Python package does not implement
login. The npm package's command is `mandala`, and this package's is
`mandala-py`, so the two can be installed together. Omitting `--workspace` requests
account scope. Review the device and scope shown in the browser before approving.

```python
from mandala_computer import Client, AsyncClient

client = Client(profile="Work")
async_client = AsyncClient(profile="Work")
# Close with client.close() / await async_client.aclose(), or use context managers.
```

Authentication is selected once when a client is constructed, in this order:

1. An explicit `api_key` (trimmed; empty or non-string values fail).
2. A nonempty, trimmed `MANDALA_API_KEY`.
3. A profile from `~/.mandala/credentials.json`: explicit `profile`, then
   nonempty trimmed `MANDALA_PROFILE`, then the file's `default_profile`.

`None` means an option is absent. Profile names are case-sensitive. Explicit or
environment keys bypass the credential file completely, including an unused
profile selector. You can still create a key at Settings → Credentials → API
keys and pass `Client(api_key=...)` or set `MANDALA_API_KEY`.

A saved profile binds its key to its stored canonical base URL. A supplied
`base_url`, or otherwise a nonempty `MANDALA_BASE_URL`, must match that entire
base after normalization, including its path prefix. HTTPS is required except
for an explicitly saved loopback HTTP target. File-backed requests do not follow
redirects. With explicit or environment keys, requests retain their existing
base precedence: `base_url`, `MANDALA_BASE_URL`, then
`https://app.mandala.computer/api/v1`.

The shared store is supported on POSIX systems with verified file protection:
`.mandala` must be a real directory owned by the current user with mode `0700`;
`credentials.json` must be an owned regular file with mode `0600` and one link.
Symlinks, hardlinks, malformed files, unknown versions, files over 64 KiB and
stores over 100 profiles fail locally. Every profile is validated. There is no
working-directory or alternate-store search. Windows file protection is not
implemented; explicit or environment keys remain usable there. The store
contains Mandala API credentials and descriptive scope metadata, never model
provider keys or passwords.

A running client keeps its selected key and base after the file changes. Create
a new client to load a replacement. Revoking the device-named key in Settings →
Credentials → API keys makes requests fail with `AuthenticationError` and the
server's reason; the SDK does not switch profiles, reread the store, or start
login after a 401.
The existing Python CLI inherits file authentication, with `MANDALA_PROFILE=Work`
selecting a profile for terminal, SCP and webhook commands.

`timeout` is the per-request budget, 60 seconds unless a call knows it needs
longer. `http_client` takes an `httpx.Client` (or `httpx.AsyncClient`) of your own
if you have proxies or certificates to configure. Every request carries
`User-Agent: mandala-computer-py/<version> python/<version> httpx/<version>`,
which replaces httpx's default (one set on your `http_client` included);
`user_agent="my-app/1.2"` appends your own token to it.

```python
from mandala_computer import Client

client = Client()

c = client.computers.launch(template="base")
try:
    c.open("https://example.com")  # on the screen, not as root
    c.click(640, 400)
    c.type("hello")
    png = c.screenshot()
finally:
    c.delete()
```

`launch()` creates once, waits for the disk, starts the computer if needed, and
returns when its guest agent answers. Guest readiness does not guarantee that
the visible desktop has finished logging in. Every `create()` option is accepted;
`start=False` is sent unchanged to create, then launch starts the computer after
its disk is ready. An already admitted start is waited on, and failed starts are
reported without retrying them. With `secrets` bound, it also waits until they
have reached the desktop, so the first command on the returned computer sees
them; a delivery that failed raises, naming why. With a browser proxy (sent, or
a template's default) it waits until the guest has it, and with an
`egress_proxy` naming `credentials_secret_id` until the computer's host holds
them, since every connection the computer opens is closed until then.

`launch(timeout=600)` allows a longer build. The default readiness budget is 180
seconds, or 300 for a macOS computer (which can take about five minutes to
boot), beginning after create returns. Disk, running, guest, secrets and proxy
waits share the remaining budget, including elapsed start work. Create and start
retain their usual transport deadlines, so this is not a total wall-clock limit
on launch. `poll` defaults to 3 seconds for every stage. The async equivalent is
`await client.computers.launch(...)` on an `AsyncClient`; task cancellation
propagates normally, as does interruption of a synchronous launch.

The returned computer is persistent. A failed or cancelled launch can leave a
computer behind; SDK errors after creation include its id and keep their type
(including `TimeoutError`). No failure automatically deletes it. The `finally`
above cleans up after a successful return; use the id in a readiness error to
inspect or delete a computer whose launch failed.

For cleanup tied to a context manager, use `ephemeral()`:

```python
with client.computers.ephemeral(template="base") as c:
    c.wait_for_guest()
    c.open("https://example.com")
# computer is destroyed here, even if the block raised
```

`open()` puts a URL on the screen; `exec()` without `desktop=True` runs as `root`
with no display, where nothing with a window can start. See [Launching GUI
applications](#launching-gui-applications).

For a computer that outlives the block, use `create()` — it never deletes:

```python
c = client.computers.create(name="dev", cpu=4, ram_mb=8192)
c.wait_until_running()
...
c.stop()
```

`start=False` creates it stopped. `resolution="1920x1080"` (or `"WxHxDEPTH"`)
sets the screen, which defaults to `1280x800x24` and is then fixed for the life
of the computer — the display is part of the machine QEMU builds, so there is no
method that changes it later. Pick it deliberately if a model is going to drive
the desktop: every coordinate it produces is in that space. On a macOS computer
the screen size is fixed: leave `resolution` out (a plain size is ignored, one
with a depth is a 400), and read `c.screen` after
`wait_until_running(timeout=300)`, because the create answer carries a
placeholder.

Computers are Linux desktops unless the account has been granted another
operating system. macOS computers (`os == "macos"`) are available on request,
per account, and show as `capabilities.macos`. They run on pay as you go (and
Internal), and an owner must accept Apple's macOS licence before one starts
(`MACOS_PLAN_REQUIRED` / `MACOS_LICENCE_REQUIRED` otherwise). An account's macOS
computers all live on one Mac, which holds at most two, counting stopped,
suspended and building ones, and keeps each one's memory aside until it is
deleted. A create or clone that does not fit is a `503` `UnavailableError`,
usually with `code` `host_full`, and nothing is created: delete one of them,
because stopping or suspending does not free the place. A clone needs a free
place and as much memory as its source has. A macOS computer's settings cannot
be changed after it is created: `rename()`, `resize()`, `set_idle_suspend()`,
`set_end_time()`, `set_browser_proxy()` and `set_egress_proxy()` all raise
`ConflictError` with `reason` `unsupported_on_macos`, which never clears. Choose
its name, CPU and memory at create; its disk is always its template's size.
Windows computers (`os == "windows"`) come only from an administrator's grant to
the account, shown as `capabilities.windows`; no plan includes them, and such a
computer cannot be cloned, resized or moved. Read the account's capabilities (or
a computer's `os`) rather than assuming Linux; where this README says a feature
is Linux-only, macOS and Windows computers refuse it. On a macOS computer these
also raise a `ConflictError` whose `reason` is `unsupported_on_macos`, which
never clears: `start_exec()` and `exec(desktop=True)`, file transfer and
`list_directory()`, `windows()` and window actions, the clipboard, snapshot
schedules, creating a browser connection or a credential gateway binding,
publishing an artifact, SSH, and creating or changing a public URL.

### Sizes

Rather than inventing numbers, name a size. `client.sizes.list()` is the
catalogue — each entry is a template plus a CPU/RAM/disk shape, and these are
the shapes the platform keeps pre-booted, so a create that names one is
typically answered from the warm pool in about a second where a custom shape
boots cold:

```python
for s in client.sizes.list():
    print(s.id, s.cpu, s.ram_mb, s.disk_gb, s.allowed)

c = client.computers.create(name="dev", size="large")
```

`size` sets the template and the three numbers together, so it cannot be
combined with `template`, `cpu`, `ram_mb` or `disk_gb` — that raises
`ValueError` before any request is made. Explicit numbers remain fully
supported, and `allowed=False` rows name the `cheapest_plan` that would take
them.

`ephemeral()` and `create()` are separate on purpose. Deleting a computer
destroys its disk, so tying that to a `with` block is only safe when the block is
unambiguously the machine's whole lifetime — which `ephemeral()` declares and
`create()` does not.

A create that builds a computer which then will not boot is not an error. The
machine exists and consumes resources, so it comes back — stopped, with the reason on
it — rather than being thrown away with an exception:

```python
c = client.computers.create(template="base")
if c.start_error:
    print(c.start_error)  # e.g. "no host had room to start it"
    c.start()  # often works on a second attempt
```

On a macOS computer check `c.status` instead: a create without secrets never
sets `start_error`, and a boot that fails after the create answered is not
reported there either. `building` means it is booting (allow about five minutes,
as `c.wait_until_running()` does), and `stopped` after that means the boot
failed. `stopped` on the create's answer means the start was refused, unless the
computer has secrets and no `start_error`: then it may have begun to boot, so
wait for it. `c.secrets_error` says why a boot was stopped for its secrets.

### Your own templates

A template is a `mandala/v1` document — the image family it resolves to, what it
is layered onto, and the shape a computer gets when the create names no numbers.
Publishing one gives it a ref you can launch by name.

Templates are the account's catalogue, not a workspace's, so publishing,
reading one of the account's own back and retiring need an account-wide key.
An API key confined to a workspace is refused all three with a
`PermissionDeniedError` (403); it can still list templates, read `system` ones
and launch a computer from a template by its ref.

```python
from pathlib import Path

doc = Path("devbox.yaml").read_text()

# Worth doing while you iterate: this reports EVERY problem at once, and claims
# no ref. It does not raise for an invalid document — that is the answer.
check = client.templates.validate(doc)
if not check.valid:
    raise SystemExit("\n".join(check.problems))

t = client.templates.publish(doc)
c = client.computers.create(template=t.ref)
```

When `create()` returns a 409 with `body["code"] == "template_image_preparing"`,
inspect `body["preparation"]`: it retains the server's `state` and `error`,
including failed preparation. A failure needs diagnosis before a deliberate
retry. `APIError.retry_after` preserves the `Retry-After` header as seconds,
including HTTP dates; absent or malformed metadata is `None`.

For an explicit continuation, wait the returned delay, repeat **all original
create arguments, including the same template**, and add the returned
`template_transfer` token. The token and template must be nonempty strings;
`size` cannot be combined with a token. An opaque token is sent unchanged,
including surrounding whitespace. A missing or different template can produce
`NotFoundError`. The token preserves the selected build, **not create
idempotency**: stop after success and never blindly retry an ambiguous or lost
response. `is_transient()` returns `False` for this preparation refusal,
including preparation still in progress.

This helper accepts only a preparation response with usable continuation
metadata. It surfaces failed preparation for diagnosis:

```python
def preparation_retry(error):
    body = error.body
    if not isinstance(body, dict) or body.get("code") != "template_image_preparing":
        raise error
    preparation = body.get("preparation")
    token = body.get("template_transfer")
    if (
        not isinstance(preparation, dict)
        or preparation.get("state") not in ("preparing", "copying", "ready")
        or not isinstance(token, str)
        or not token.strip()
        or error.retry_after is None
    ):
        raise error
    return error.retry_after, token
```

A synchronous caller can make one deliberate continuation attempt:

```python
import time
from mandala_computer import ConflictError

original = {"template": t.ref, "name": "dev", "cpu": 4, "ram_mb": 8192}
try:
    c = client.computers.create(**original)
except ConflictError as error:
    delay, token = preparation_retry(error)
    time.sleep(delay)
    c = client.computers.create(**original, template_transfer=token)
```

The async equivalent uses the same original arguments and validation:

```python
import asyncio
from mandala_computer import ConflictError

original = {"template": t.ref, "name": "dev", "cpu": 4, "ram_mb": 8192}
try:
    c = await client.computers.create(**original)
except ConflictError as error:
    delay, token = preparation_retry(error)
    await asyncio.sleep(delay)
    c = await client.computers.create(**original, template_transfer=token)
```

A second refusal is surfaced in both examples so the caller can inspect the
new state and decide whether another bounded continuation is appropriate.

**The namespace is your account.** `metadata.namespace` has to be your account
id — anything else is a `PermissionDeniedError`, `system` included — and this SDK
does not rewrite it, because publishing a ref that is not the one in your file
would be worse than refusing.

**A ref is immutable.** Publishing the identical document again succeeds and
changes nothing, so a pipeline that republishes on every commit is safe.
Publishing a *different* document under the same ref is a `ConflictError`; bump
`metadata.version`. What counts as different is the digest, so a changed label is
a change. Retrying does not help with any of `publish()`'s 409s — a different
document under a ref, a retired ref, or one of the per-account ceilings — so
each carries a permanent `reason` (the platform's own, or `"exists"` where it
sent none) and `is_transient()` answers `False`.

**Two digests, and one of them is sometimes a sentence instead.** `doc_digest`
covers the whole document and changes with anything that changes what it means,
a label included — not with comments, key order, whitespace or YAML versus
JSON; `build_digest` covers only
what decides the image, so comparing it against a previous run is how you tell
whether an edit means a rebuild. A document naming a parent in `spec.from` gets
`build_digest_needs` *instead* of `build_digest` — the two are alternatives, not
a pair, and `build_digest` is present only for a document with no `spec.from` —
because a layered document's build digest depends on the contents of
the base image, which only a host holding it can compute. There is nothing to
fetch beforehand: the digest is computed when the build runs.

```python
if check.build_digest is None and check.build_digest_needs:
    print(check.build_digest_needs)
    # "the contents of acme/base's image, which only a host holding that image
    # can compute; the digest is computed when the build runs"
```

`check.canonical` is the document as `doc_digest` was taken over it — compact
JSON, key order and whitespace normalised — so you can check the binding rather
than trust it:

```python
import hashlib

mine = "sha256:" + hashlib.sha256(check.canonical.encode()).hexdigest()
assert mine == check.doc_digest
```

Read one back — yours or `system`, so you can see what you are layering onto.
This needs the member role or higher; a viewer can only `list()` the catalogue:

```python
base = client.templates.get("system", "base")

# Your namespace is your account id — the one `metadata.namespace` carries, and
# the first half of any ref you published.
namespace = t.ref.split("/", 1)[0]
pinned = client.templates.get(namespace, "devbox", version="1.0.0")
```

Without `version` you get the newest, which is also what a create naming the
unpinned `namespace/name` resolves to. `client.templates.list()` is the
catalogue of what you can launch — each row's `ref` is what `create()` takes —
and `client.templates.schema()` is the JSON Schema for a `mandala/v1` document,
returned as it arrives. Its URL needs an API key, which an editor will not send,
so save it to a file and point the editor or validator at that:

```python
import json

with open("mandala-v1.schema.json", "w") as f:
    json.dump(client.templates.schema(), f)
```

The catalogue is a list-compatible `Listing[Template]`. Check `is_complete`
before treating a missing template as unavailable: a host outage can return HTTP
200 with a partial or empty catalogue. `incomplete=0` still means partial; only
`incomplete=None` means complete. This route needs no `allow_partial` flag. Each
`Template` exposes optional `desktop` and `icon` fields alongside `ref`. Missing
fields remain `None`, and `raw` preserves the original response. For a Linux
template Mandala publishes, `desktop` being `None` means X11, or a host too old
to say. It is always `None` on a template you published, even a Wayland one:
read `spec.desktop` in its document, or `Computer.desktop` on a computer created
from it. The SDK preserves the advertised value and uses the same public window
and clipboard routes for both protocols.

#### Retiring one

```python
client.templates.retire(namespace, "devbox", version="1.0.4")  # one version
client.templates.retire(namespace, "devbox")  # every version
```

Omitting `version` retires the **whole name** — deliberately not `get()`'s "the
newest", which on a delete would let a loop walk backwards through a history it
never asked about. An empty string is refused before it is sent, for the same
reason.

**Computers are not affected.** A computer is built from the image the ref
resolved to and holds no reference to the document, so anything already running,
stopped or suspended is untouched. What a retire breaks is resolution: a *new*
create naming the ref is refused.

**The ref stays spoken for, and still counts once.** Publishing it again is a
`ConflictError`, identical bytes included, and `refs_claimed` on the result does
not go down — it is the count against a much larger, separate ceiling than
`templates`. A ref you retired is a `NotFoundError` whose message names the date
it went, rather than claiming the template never existed; read the message before
concluding you mistyped something.

### Building one

A document that declares `spec.build` steps or `spec.env` has to be compiled
into an image before anything can launch it. That is minutes of work — an agent
image is roughly fifteen — so it never blocks:

```python
build = client.builds.start(doc)
out = client.builds.wait(build.id)

if out.status != "succeeded":
    # There may be no failed STEP: most of a build is copying the base image, and
    # a build that dies in `staging` or `copying` never reaches the first one.
    failed = next((s for s in out.steps if s.status == "failed"), None)
    where = f"step {failed.n} ({failed.kind} {failed.label})" if failed else f"phase {out.phase}"
    print(f"{where} failed: {out.error}")
```

`spec.from` has to name a `system/...` template; anything else is a `400`.

**Builds need an account-wide key and the member role or higher, reads
included.** Builds are the account's, like the templates they build: an API key
confined to a workspace gets a `PermissionDeniedError` (403) from every `builds`
method — `start`, `list`, `get`, `cancel`, `progress`, `events` and `wait`
alike. A viewer's key gets the same from every one.

**One build runs at a time per account.** While one is running, `start()` is
refused with a `RateLimitError` (`429`). So is one past your plan's builds for a
rolling day; the message says which. `client.builds.cancel(build.id)` stops a
running build: it answers the build still `running`, and once it has stopped,
usually within seconds, `get()` or `wait()` reads it `failed` with an `error`
that says it was cancelled. Cancelling a build that has already finished is a
`ConflictError`. It launches a computer from a
published template by its ref instead.

**Kept builds use your storage pool.** Each build the account keeps counts its
template's `disk_gb` against the pool your computers' disks use, and `start()`
raises `PlanLimitError` (`402`) when there is no room. Retire template versions
you no longer launch to free theirs, once no computer or snapshot uses them. A
build's output, including the output inside `error`, is kept for 90 days after
it finished.

**Build secrets.** `spec.secrets` lets build steps read secrets you have stored,
each named by id and by the environment name it is read as — `{id: csec-…, as:
NAME}` — and never by value. They are resolved among the account-wide secrets
when the build is submitted, and the revision each had then is the one the
build reads. A document may name at most 32, and `templates.validate()` does
not check that limit. A malformed reference is a `400` saying what is wrong; one
that does not resolve is a `400` with one sentence for every reason (deleted,
never there, a workspace's, another account's) — neither is worth retrying. A
secret that cannot be delivered (its value cannot be read, is not text an
environment variable can carry, or it was deleted or left scope while the build
was admitted) is a `409` with `reason` `unsupported`, final until you replace it
or name another; a platform with no secrets keyring is a `503`, worth retrying.
Of the other `409`s from `start()`, only `reason` `contention` (every builder
busy or full) is worth retrying, and it can take up to about 45 minutes.
`unsupported` (builders needing operator recovery, or none holding the parent
image) is not. `is_transient()` makes this call for you.

`wait()` does **not** raise for a build that failed. `succeeded` and `failed` are
two situations with two remedies — one has an image, the other has a step to fix
— and an exception flattens them into "something went wrong". Read `status`.

For a terminal, stream it instead of polling:

```python
for p in client.builds.events(build.id):
    print(f"{p.phase} {p.step}/{p.of} {p.note}")
```

Each event is news — the platform sends one only when something moved — and the
last one is the `done`, **including for a build that failed**. An `error` event
means the *stream* could not go on and says nothing about the build; it raises,
and says so. One that carries a status, such as the `401` with
`reason: "revoked"` sent when the caller's key is revoked mid-stream, raises the
class that status has on any route (`AuthenticationError`,
`PermissionDeniedError`, ...) with its `reason` and `request_id`. An account may
hold eight streams open at once. To stop reading
early, close the iterator — `contextlib.closing()` — rather than `break` out of
it.

`client.builds.list()` is every build on the account, `get(id)` is one, and
`progress(id)` is the same record `wait()` returns, read once. Identical documents
normally share an image, which is what makes a repeated build cheap;
`start(doc, no_reuse=True)` builds again even when an image already carries this
document's build digest.

After a successful build, launch the published template with
`client.computers.create(template=t.ref)`. A pinned template version selects
the latest successful image built from that exact document; an unpinned ref
first selects the newest published template version. Existing computers keep
their original image when a later build becomes available.

A create may need to prepare that image before it can launch. Follow the
[template preparation guidance](#your-own-templates) for a
`template_image_preparing` response: inspect its state and error, then make a
deliberate continuation with the returned delay and token and all original
create arguments. For other image refusals, inspect the response before deciding
whether to rebuild or retry.

Two of those refusals never clear, and both arrive as a `400` — a bare
`APIError` rather than the `UnavailableError` a `503` becomes, because a retry
loop reads a `503` as an answer worth waiting for and these are not. A document
that builds into a family this account may not build into is one: no hypervisor
will launch it, and what changes the answer is publishing a new version, not
sending the create again. A document that builds nothing and names an account
family is the other: a create is served only from the families that ship with
the product.

The refusals beside them mean something else. A `409` — `ConflictError` — says
no verified image for this exact document is available yet: finish the build,
or restore an image that has gone missing or is still being verified. A `503`
— `UnavailableError` — says no hypervisor has an image for that template *right
now*, which is the one that can clear as it stands. A create can answer `503` for
capacity as well, and that one is worth a smaller size rather than only a wait.
A macOS create is different when the account's Mac already holds two computers:
neither a smaller size nor a wait helps, only deleting one of them (see
`host_full` under [Errors](#errors)). A create answered `503` may still have
made a computer, though — the platform answers a failure after the request was
sent the same way — so list your computers before sending it again.

Everything here has an async twin: `await client.templates.publish(doc)`,
`await client.builds.wait(build.id)`, and `async for p in client.builds.events(...)`.

### Suspending

A suspend writes the guest's RAM to disk and gives the host its memory back.
It is a pause, not a stop: `start()` afterwards resumes the same session — same
processes, same open windows — in about a second, instead of booting.

```python
c.suspend()
c.is_suspended  # True
c.suspended_at  # when the session was saved
c.start()  # resumes it; ~1s, not a boot
c.stop()  # discards the session instead
```

`start(resume_only=True)` resumes a saved session without cold-booting a stopped
computer. If no saved session remains, the request succeeds and the computer
stays stopped. The method refreshes and returns the computer; check its state
when you need to know whether it is running. The async client accepts the same
keyword. Omit it (or pass `False`) for the ordinary start behavior.

On a suspended macOS computer, `start(resume_only=True)` waits until the
computer is running, up to about four minutes, and raises `ConflictError` if it
does not come up. Use a client with a longer `timeout` (for example 300) for
that call; the default is 60 seconds.

After a stopped no-op, do not chain `wait_until_running()` or `wait_for_guest()`.
Both reject a stopped computer the platform reports it is holding nothing for,
which is the ordinary case here; where it reports nothing at all they wait
instead, and spend the whole timeout. Call ordinary `start()` if you intend to
boot the computer.

This option requires platform support for `resume_only`. Older servers may
ignore the parameter and cold-boot a stopped computer; the SDK cannot infer
support from a successful response.

`stop()` asks the guest to shut down and gives it time to. `stop(force=True)`
skips the asking and pulls the power — the equivalent of holding the button in.
It is what to reach for when a guest will not come down on its own, and it loses
whatever had not been written to disk.

`restart()` is refused with `ConflictError` while a session is saved, since it
would have to guess which of those two you meant. Start it or stop it first.

A refused `suspend()` says whether this attempt got as far as saving.
`suspend_not_started(err)` is `True` when the platform refused this call before
it paused or saved anything, so you can suspend again later (after a 503 for
lack of disk space, for example, or the 507 with `code` `insufficient_storage`
that a macOS computer answers for the same shortage). The same idempotency key
can be used again, except after that 507 or a macOS 503 with `code`
`suspend_failed`: their key is spent and answers 409
`idempotency_outcome_unknown`, so use a new one (`suspend()` sends a fresh key
unless you pass `idempotency_key=`). It says nothing about the computer's
current state: a computer that was already suspended keeps its saved session
even when a later suspend is refused this way. When it is `False`, this call may
have saved a session. Either way, `refresh()` before `stop()` or `restart()`: a
stop discards a saved session.

`suspend()` answers once the memory is on disk, which is usually seconds but can
be minutes for a computer with a lot of memory, a busy disk or a macOS computer,
so it waits up to 1880 seconds rather than the default 60. If the answer is lost
anyway (a `ConnectionInterruptedError`, which includes `RequestTimeoutError`),
the suspend may still be running or may have finished: `refresh()` before
`stop()` or `restart()`.

```python
from mandala_computer import APIError, suspend_not_started

try:
    c.suspend()
except APIError as err:
    if not suspend_not_started(err):
        c.refresh()  # this call may have saved a session; do not stop() it blind
    raise
```

Whatever `suspend_not_started(err)` says, read the computer before any
destructive lifecycle action such as `stop()` or `restart()`.

Only a `ConflictError` with `reason` `contention` clears on its own. With
`unsupported` (a session its secrets never reached) it needs a stop and a
start, and with no `reason` it is unclassified. A macOS computer with any secret
bound cannot be suspended at all (`code` `secrets_bound`, `reason`
`unsupported`), and a stop and a start does not change that: `stop()` it
instead, which ends its session, or remove every binding with `set_secrets([])`
and then `stop()` and `start()` it. A binding removed or renamed while it ran
has the same effect until it boots again.

**A computer can suspend without you asking.** Its host may suspend one nobody
has used for the host's idle window. That window is set per host (30 minutes by
default) and can be off, so do not count on it: use `set_idle_suspend()`, or
suspend or stop the computer when you are done. Input, `exec()`, file transfers
and `set_clipboard()` all count as use and resume it automatically;
**`screenshot()` and `clipboard()` deliberately do not**, so a loop that only
polls the screen — or waits for somebody to copy something — can watch its own
machine go down under it. The two reads differ in what happens next:
`screenshot()` keeps answering with the picture saved at the suspend (except on
a macOS computer, which has none and raises `ConflictError` with
`reason == "unavailable"`), while `clipboard()` starts raising `ConflictError`,
because a suspended computer has no clipboard to read. Drive the desktop, or
accept the resume.

`wait_until_running()` raises rather than spinning if it finds a suspended or
stopped computer **that nobody is starting**, because that state does not
resolve on its own — `start()` is the fix. One whose start the platform has
already admitted is waited for: a boot reads as stopped and a resume as
suspended until the guest process exists, so those two statuses do not say on
their own whether anything is coming.

### Showing somebody the desktop

Every fresh response that *is* one computer carries the credentials and URLs to
open its live desktop, so putting a screen on your own page costs no extra call
(a replayed one does not; see below):

```python
c = client.computers.get("vm-0a1b2c3d4e5f")
c.vnc.embed_url  # watch-only, drop straight into an <iframe>
c.vnc.url  # full control: keyboard and pointer (clipboard only on some guests — see below)
c.vnc.view_url  # watch only — the platform drops input on this socket
```

Two credentials, because they are not the same permission. `view_token` cannot
type even from a patched client, and the guest's clipboard does not come back
over it either — the daemon takes that capability out of the connection as it is
negotiated, so whatever the person at the desktop copies, a password included,
is not visible to whoever holds the watch-only link. `token` is root-equivalent
on that machine. Neither is your API key — which is every computer on the account, forever, and
must never reach a browser.

Neither expires on a timer, but both are reissued. On one computer, a restart or
a move to another workspace reissues both (a stop followed by a start does not).
On every computer of the account, both are reissued when anyone is removed from
the account or lowered to viewer, the account or someone on it is suspended, a
credential is revoked as leaked with its desktop links, two-factor
authentication becomes required while someone on the account has none, or
someone on an account that requires it turns theirs off or has it removed.
Losing seats reissues both when a member or owner loses a seat, and only
`view_token` when only viewers do. After a reissue the old credential is refused
for new connections, and the computer's open desktop, terminal and event sockets
are closed. So a published `embed_url` can stop working though no computer
restarted: read the computer again (`c.refresh()` or `client.computers.get(id)`)
rather than cache the URL or the tokens.

A computer takes at most 16 desktop connections at once, and at most 12 of them
may be watch-only (`view_url` and `embed_url`) or through a share link, so an
embed with more viewers than that turns the rest away. Across all of one
account's computers on the same server the limits are 48 and 40, and a busy
server can allow fewer. They count against the account that owns the computer,
whoever is connected. A connection past a limit is refused with a `409` on the
WebSocket upgrade, with no `reason` (code in a browser sees only a failed
connection), and retrying does not help until an open connection closes. These
limits do not apply to a macOS computer.

Whether the clipboard crosses that socket is a property of the computer, and
`c.vnc.clipboard` is the field that answers it:

```python
if c.vnc.clipboard:
    ...  # the RFB clipboard path was provisioned on this computer
```

It reports *provisioning*, not live health — the vdagent channel QEMU was given
at cold boot, together with whether the image this computer was built from was
verified to ship `spice-vdagent`. Somebody with root in the guest can install,
remove or stop the agent afterwards and the field will not move. It is also
always `False` on `view_url`, where the `False` is about the credential rather
than the computer.

`True` means the transport is open, which is not the same as a copy or a paste
succeeding. The first paste of a session is often dropped, because the guest
*pulls* the text and vdagent may not own the selection yet, and a browser will
not hand over the guest's clipboard without focus and permission. A client of
your own also has to negotiate the extended-clipboard pseudo-encoding — that is
QEMU's only door to the guest's clipboard, so an RFB client that does not offer
it receives nothing however the guest is configured. `False` means a paste
reaches QEMU and stops, silently, with nothing to catch.

A `False` is sometimes fixable. The channel is hardware and comes from a *cold*
start: stop the computer and start it again. Restarting a *running* computer
does not do it — that resets the guest rather than rebuilding the machine QEMU
was given. The agent comes from the image, which a computer keeps for life, so
one built before the agent shipped needs the package installed in the guest —
you have root there — or replacing with a newly created one. Windows guests
never have it, whatever the hardware says. A resumed or snapshot-restored
session keeps the topology of the capture it came from, so a computer that had
the channel can come back without one and reacquires it on its next stop and
start; the field is computed per response rather than stored, so it follows that
rather than going stale. Keep the route below whichever you get.

[`clipboard()` and `set_clipboard()`](#the-clipboard) are the route to build on
for Linux and Windows computers — the reliable one, not merely the fallback —
because they need nothing of the *hardware*: no cold boot, no permission from a
browser. On Linux they ask one thing of the image (its desktop's clipboard tool:
`xclip` on X11, `wl-clipboard` on Wayland) and say so in the answer when it is
missing, which is one condition stated instead of two inferred. A macOS computer
refuses both with a `ConflictError`, `reason` `unsupported_on_macos`. Where the
socket *does* carry the clipboard the two do not fight over it: those methods
write the same X `CLIPBOARD` selection the agent then offers onward.

Each socket's credential has a field of its own: `vnc.token` for `url`,
`terminal_url` and `events_url`, and `vnc.view_token` for `view_url`. The socket
URLs also carry it today, in a `token` query parameter; do not read it from
there, because the URLs are not promised to keep carrying it. Where
`c.vnc.subprotocol_auth` is `True` the computer also takes the credential in the
WebSocket handshake instead, which keeps it out of the request line proxies and
access logs repeat. The URL form is deprecated as of 2026-12-12 and stops
working on 2027-01-11: from that date a socket that presents its credential
only as `?token=` is refused with the `401` a missing credential gets. Open the
URL with any `token` removed (keep every other parameter) and offer two
subprotocols: the socket's own (`binary` for `url` and `view_url`, `mandala.v1`
for `terminal_url` and `events_url`) and `mandala.auth.` followed by the
credential from its field as base64url without padding:

```python
import base64


def auth_entry(credential: str) -> str:
    return "mandala.auth." + base64.urlsafe_b64encode(credential.encode()).decode().rstrip("=")


protocols = ["binary", auth_entry(c.vnc.token)]  # with vnc.url, token removed
```

`c.events()` and `mandala-py terminal` do this for you when the flag is set,
with the credential from `vnc.token`, so they work the same whether or not the
URL carries `?token=`. Where the flag is not set they open the URL as returned,
the only form such a computer takes; that is refused from 2027-01-11 too, so
check before then that the computers you use report `subprotocol_auth` `True`.

`vnc` is `None` on a computer that came from `list()`. That is deliberate on the
platform's side: a desktop credential in every list response is a credential in
every log line that ever captured one. Call `refresh()` to get one.

It is `None` on a replayed answer too: a create, clone or rename sent again
under an `idempotency_key` the platform already answered comes back as the
stored answer, and the platform strips desktop credentials from what it stores.
`refresh()` fetches them. `launch()` is unaffected, because its waits refresh.

### Async

`AsyncClient` mirrors `Client` method for method — same names, same arguments,
same errors. Everything that performs IO is a coroutine.

```python
import asyncio
from mandala_computer import AsyncClient


async def main():
    async with AsyncClient() as client:
        async with client.computers.ephemeral(template="base") as c:
            await c.wait_for_guest()
            png = await c.screenshot()
            await c.type("hello")


asyncio.run(main())
```

Independent calls can overlap:

```python
templates, computers, snapshots = await asyncio.gather(
    client.templates.list(), client.computers.list(), client.snapshots.list()
)
```

One caveat worth knowing: the platform serialises QMP access **per computer**, so
concurrent screenshots or input against the *same* machine queue server-side.
Concurrency pays off across different computers, and for overlapping the waiting
rather than the work.

### Renaming

```python
c.rename("build box")
c.name  # "build box" — the handle is updated in place
```

The name is a label; nothing is derived from it, and it need not be unique. The
id is what identifies a computer, so renaming moves nothing and invalidates no
handle, id or snapshot anyone is holding.

The server trims surrounding whitespace and control characters and caps the
result at 64 characters, so read `c.name` back rather than assuming it kept what
you sent. An empty name raises `ValueError` before the request goes out.

Snapshots already taken keep the name they were captured under. While the
computer exists they are listed under its current name; once it is deleted they
fall back to what it was called at the time, which is then the only thing left
identifying where those bytes came from.

Not supported on macOS computers: `ConflictError`, `reason`
`unsupported_on_macos`.

### Resizing, and the idle window

```python
c.stop()
# must not be running; a suspended computer is accepted but loses its saved session
c.resize(cpu=4, ram_mb=8192)  # disks grow only
c.set_idle_suspend(120)  # minutes untouched before the host suspends it
c.set_idle_suspend(0)  # never suspend it (capped per plan)
c.set_idle_suspend(None)  # back to the host's own sweep
```

A resize of a running computer is refused with `ConflictError`, `reason`
`running`: stop it and send it again, because waiting or starting does not clear
it. A suspended computer counts as stopped, so its resize is accepted, and its
saved session (the open desktop and memory) is discarded for good; the next
start is a cold boot. A memory snapshot taken before the resize cannot be
restored afterwards either.

`0` means never: no idle suspend and no eviction under memory pressure. It is
capped per plan — Studio 1, Swarm 4, none on any other plan — and one
past the cap raises `PlanLimitError`. The most a host accepts is 10080 minutes
(a week); more is a `400` from the host. A negative number raises `ValueError`
before anything is sent.

Three methods rather than one `update()`, because the platform refuses these in
combination and is right to: a resize needs the computer stopped and the other
two do not, so one request could not honour both without applying half of it.

`c.idle_suspend_min` is `None` on a computer with no override of its own: it
follows its host's own window, 30 minutes by default, which can also be off. The
host's number is deliberately not reported in its place, because it is a
property of the host and changes when an operator changes it.

The screen is not part of this. `resolution` is fixed for the life of a
computer — it is chosen at [create](#use) and nowhere else.

Not supported on macOS computers: `ConflictError`, `reason` `unsupported_on_macos`.

### Ending at a set time

```python
c = client.computers.create(size="base", ends_in_hours=4)  # or ends_at=
print(c.ends_at)
c.set_end_time(ends_in_hours=1.5)  # move it; or set_end_time(ends_at)
c.set_end_time(None)  # clear it
```

At that moment the host stops the computer, as `stop()` would, keeping its disk.
It happens once and is then cleared, so a later start runs until stopped. A
computer already stopped stays stopped, and the end time is spent all the same.
It moves with the computer between hosts, and a clone does not inherit it.
`ends_at` is an aware `datetime` or an RFC 3339 string with a time zone, 10 minutes
to 366 days ahead; `ends_in_hours` is hours from now, fractions allowed, at most
8784. Send one or the other. A host that cannot keep end times raises
`ConflictError` with reason `unsupported`.

Not supported on macOS computers: `ConflictError`, `reason` `unsupported_on_macos`.

### A proxy for the browsers

`browser_proxy` sends a Linux computer's browsers — Chromium, Chrome and
Firefox — through a proxy, as a locked policy each reads when it starts. Nothing
else on the computer uses it: `exec()`, a terminal and every other program reach
the network directly. Set it at create, or with `set_browser_proxy()`, which
replaces the setting whole; `None` removes it. Which proxies are accepted is the
platform's rule, and a value it refuses raises `APIError` (400) with its
sentence; only the shape is checked here.

```python
c = client.computers.launch(
    template="base",
    browser_proxy={"server": "http://proxy.example.com:3128", "bypass": ["<local>", "*.internal"]},
)  # launch waits for the guest to have it

c.set_browser_proxy({"server": "socks5://127.0.0.1:1080"})
c.wait_for_browser_proxy()  # before starting a browser that must use it
c.browser_proxy  # BrowserProxy(server='socks5://127.0.0.1:1080', bypass=())
c.set_browser_proxy(None)  # browsers go out directly again

# A template you published can carry a default proxy (spec.browser_proxy),
# which a create that leaves browser_proxy out inherits. To opt out of it:
from mandala_computer import NO_BROWSER_PROXY

c = client.computers.create(template="acme/scraper", browser_proxy=NO_BROWSER_PROXY)
```

A template's default proxy is inherited exactly as if it had been sent: the
create is a cold boot, `launch()` waits for it, and a host that cannot launch
one yet answers `409` with reason `unsupported`. `browser_proxy=None`, the
default, means "not mentioned" and so cannot opt out; `NO_BROWSER_PROXY`
sends `null`, which creates the computer with no proxy.

A running computer has a change within seconds; `browser_proxy_pending` is true
until it does, and `wait_for_browser_proxy()` waits on it. A stopped or
suspended computer is given the setting as it starts. A browser already running
when the setting changes applies it at its next start.

### A proxy for all outbound traffic

`egress_proxy` sends ALL of a computer's outbound TCP through a proxy —
`exec`, terminals, package managers and browsers alike. It is taken on the
computer's host, so nothing inside the computer is configured and nothing there
can opt out; `browser_proxy`, by contrast, covers only the browsers. The server
is `http://host:port` (a proxy that takes `CONNECT`), `https://host:port` (the
same, spoken to over TLS) or `socks5://host:port`, with an explicit port and no
username or password in it. There is no bypass list. Set it at create, or with
`set_egress_proxy()`, which replaces it whole; `None` removes it.

```python
c = client.computers.create(
    template="base",
    egress_proxy={
        "server": "https://proxy.example.com:3128",
        "credentials_secret_id": "csec-0123456789abcdef",  # a secret holding user:password
    },
)
c.egress_proxy  # EgressProxy(server='https://proxy.example.com:3128', credentials_secret_id='csec-…')
c.egress_proxy_pending  # True until the host holds the credentials
c.egress_proxy_last_error  # why proxied connections are failing, or None
c.set_egress_proxy({"server": "socks5://proxy.example.com:1080"})  # no credentials now
c.set_egress_proxy(None)  # traffic goes out directly again
```

What to expect once it is set:

- **It fails closed.** When the proxy is down or refuses, or its credentials
  have not reached the host yet, the connection fails; nothing is sent
  directly.
- **UDP to the internet and ICMP are dropped.** QUIC falls back to TCP; NTP
  and other UDP stop working.
- **DNS lookups are not proxied.** They still go to the platform's resolver.
- **Open connections are closed when the setting changes**, and when the
  computer stops.
- **A create carrying one is never answered from the warm pool**, and a clone
  does not inherit it.

`credentials_secret_id` names a secret in your store (in the computer's
workspace, or account-wide) whose value is `user:password`. The secret is NOT
bound to the computer and the computer never receives it: the computer's host
holds the value and signs in to the proxy for it. With `http://` and
`socks5://` the credentials cross the network to the proxy in clear text, so
prefer `https://` when naming them. A secret that is not there, or does not
hold `user:password`, is refused with a `400`. Replacing the secret's value
reaches the host within seconds, for connections opened after it. While a
running computer's host does not hold the value yet — just after a create or a
change, after the host restarts, or once the secret is deleted —
`egress_proxy_pending` is true and every connection is closed; it usually
clears within seconds. `wait_for_egress_proxy()` waits for it, and `launch()`
does so for you when the create's proxy, or the computer's, names credentials.

The setting is replaced whole, so a `credentials_secret_id` left out is
removed: pass the `EgressProxy` read off the computer, edited with
`dataclasses.replace`, to keep it. A value the platform refuses raises its
`400`. A host that cannot take the setting yet answers `409` with reason
`unsupported` — as does one that cannot take an `https://` proxy or
credentials yet — and one that cannot put it into effect now answers `503`,
with nothing changed unless its message says the new setting was stored. A
change answered with another `5xx`, or not answered at all, may or may not have
taken effect: read the computer, and if it names credentials and
`egress_proxy_pending` stays true, send the setting again.

Not supported on macOS computers: `ConflictError`, `reason` `unsupported_on_macos`.

### Growing past the host

A resize is refused when the size asks for more RAM than the host the computer
happens to be on can run. That refusal is an offer rather than an ending: another
host in the same region may be able to run it, and the computer can be moved
there.

```python
import mandala_computer as mc

try:
    c.resize(ram_mb=32768)
except mc.MoveRequiredError as e:
    if not e.move_possible:
        raise  # nowhere in the region can run it
    c.relocate(ram_mb=32768)  # 202 — the copy runs behind it
    move = c.wait_for_move()
    if move.state != "done":
        print(move.state, move.detail)
```

**It is a separate method on purpose.** `relocate()` copies the computer's disk
to different hardware. A resize that did that without being asked is exactly what
neither this SDK nor the platform will do, so there is no keyword on `resize()`
that quietly relocates a machine.

**The computer must be stopped**, and suspended is not stopped here — unlike a
resize, which accepts it. A saved desktop only loads on the host that wrote it,
so it cannot travel: resume and stop the computer, or discard the session, first.
Leave it stopped until the move ends: if it is started before the disk copy
begins, the move ends `failed` with nothing moved. Stop it and call `relocate()`
again.

**`wait_for_move()` does not raise for a move that ended badly**, because the
ways it can end are not one thing:

| `state` | what happened |
|---|---|
| `done` | on the new host, at the new size |
| `moved` | on the new host, at its **old** size — the move landed and the resize did not. An ordinary `resize()` finishes it where it now is |
| `failed` | nothing happened; the computer is where it was, untouched |
| `lost` | we stopped watching. It may well have completed — read the computer |

`moved` is the one to read carefully: the computer really has changed hardware,
so treating it as "the move failed" sends you looking for a machine that is no
longer where it was.

One move runs per account at a time. `client.moves.list()` is the account-wide
view — where a move you did not start is found, and how an "another computer on
this account is being moved right now" refusal gets a name.

```python
for m in client.moves.list():
    print(m.computer_id, m.state, "running" if m.live else m.finished_at)
```

The target is ours to choose and is never in the request: you are told a host in
this region, not which one.

Not called `move()`, which on a computer is the mouse pointer and has been since
before there was anything else to move. The TypeScript SDK made the same choice
for the same reason.

### Driving the desktop

Coordinates are in the computer's own screen space. That is a create-time choice
now rather than a fixed size, so read `c.resolution` (or `c.screen` for the two
numbers) instead of assuming — `mandala_computer.SCREEN_WIDTH` / `SCREEN_HEIGHT`
are the 1280×800 default, which is only what a computer that asked for nothing
else renders at. Coordinates are whole pixels: a `float` (even `640.0`) is
refused with `TypeError` before anything is sent, so round a computed position
yourself, e.g. `c.click(round(x), round(y))`. `input_batch()` is the exception:
it takes OpenAI's actions as they come.

```python
x, y = 640, 480

c.move(x, y)
c.click(x, y)
c.click(x, y, "shift")  # modifiers held for the click
c.right_click(x, y)
c.middle_click(x, y)
c.double_click(x, y)
c.triple_click(x, y)
c.drag(900, 480, from_x=x, from_y=y)  # press, move through, release
c.drag(900, 480, modifiers=("shift",))  # keys held for the whole drag
c.scroll(x, y, direction="up", amount=3)  # also "left"/"right"
c.type("some text")  # returns "physical", "unicode" or "mixed" ("vnc" on macOS)
c.paste("Café — 東京 😀")  # clipboard + Ctrl+V; shift=True for Ctrl+Shift+V
c.key("ctrl", "c")  # SDK names and X11 keysyms both work: "Return", "Page_Down"
c.hold_key("Down", seconds=2)  # for keys that mean something while held; at most 30 s, 10 on macOS
c.wait(1.5)  # a pause inside the platform; what a model's `wait` action maps to
c.cursor_position()  # (x, y), or None before anything has placed the pointer

# Full-resolution PNG (a suspended computer: its saved JPEG; a suspended Mac: ConflictError)
png = c.screenshot()
jpg = c.screenshot(width=320)  # downscaled JPEG — cheap enough to poll
now = c.screenshot(fresh=True)  # skip the cache; what a drive loop wants
# A crop in screen pixels, halved, as a JPEG: the cheaper frame to hand a model
corner = c.screenshot(fresh=True, region=(0, 0, 640, 400), scale=0.5, format="jpeg", quality=60)

res = c.exec("ls /tmp")  # native shell: bash on Linux, cmd.exe on Windows
res = c.exec("make", timeout=90, cwd="/root/src", env={"CC": "clang"})
res.ok, res.exit_code, res.stdout, res.stderr  # output is bytes
res.stdout_text  # ...and this is the text reading of it
res.output_unreadable  # check before believing an empty output
```

`type()` types plain ASCII as key events, and text with any other character
whole, by GTK Unicode composition — supported in GTK3 applications such as
Chromium and the Xfce terminal on Linux X11, and refused elsewhere. At most 400
characters; bare CR and other control characters are refused. The platform
checks the text before it resumes a suspended computer or presses anything, so a
refusal types nothing. It returns the `mechanism` the platform reports (always
`"vnc"` on a macOS computer), or `None` from one that reports none. Delivery is
not acceptance: check the target received the text. A Unicode request can take
over a minute, and the SDK waits that long. `paste()` is the fast way to insert
text (1 to 8192 bytes of UTF-8): it replaces the clipboard, leaves it replaced,
and succeeds when the shortcut was delivered, not when the application took it.
On a macOS computer `type()` takes printable ASCII, newlines and tabs only
(anything else is a 400 and nothing is typed), and `paste()` is refused with an
`APIError` (422, `reason` `unsupported_on_macos`), so neither can insert other
text there. Neither is safe to replay blind after an interrupted request — look
first.

With no coordinate, a click lands wherever the pointer already is, and a `drag`
with no `from_x`/`from_y` starts there too — refused if nothing has moved it
yet, rather than guessing at an origin. `mouse_down()`/`mouse_up()` are the two
halves of a gesture for the cases `drag()` does not cover; between them the
button is held, so pair them in `try`/`finally`.

On a macOS computer, a click, `mouse_down()`, `mouse_up()` or `scroll()` with no
coordinate acts where the API last put the pointer, not where a person has since
moved it on the desktop. While the cursor position is not known, as on a new
computer, it is refused with a `400` (`code` `invalid_input`), and so is a
`drag()` with no `from_x`/`from_y`: give a coordinate, or `move()` first. The
refusal comes when the action runs, so a suspended computer has been resumed
first.

Every one of these but `cursor_position()` takes `context=True` and then answers
the desktop as it stands just after the action: the windows `windows()` lists by
default and the `focused` one, saving a second request. An action that returns
nothing returns that `InputContext` instead of `None`, and `type()` returns a
`TypeResult` carrying both the `mechanism` and the `context`:

```python
after = c.key("ctrl", "l", context=True)
after.focused  # what has the keyboard now
typed = c.type("hello", context=True)
typed.mechanism, typed.context.windows
```

The windows are read once, straight after the action, with no settle wait, so a
window still opening may not be listed yet. When they cannot be read — a Windows
guest, a macOS computer, no desktop session — `windows` is `None` and `error` says why; the action
itself still happened, so do not send it again.

When the focused window is Chromium, the context also carries the page on
screen as `dom`, a `PageContext`: its `url`, `title`, and the interactive
elements visible in it — links, buttons, form fields — each a `PageElement`
with a box in screen pixels, so you can click one without a screenshot to find
it:

```python
ctx = c.click(640, 400, context=True)
nxt = next((e for e in ctx.dom.elements if e.text == "Next"), None) if ctx.dom else None
if nxt:
    c.click(nxt.x + nxt.width // 2, nxt.y + nxt.height // 2)
else:
    print(ctx.error)  # why there is no page, when there is none
```

Firefox, the default browser, has no `dom`, and neither does any other window:
`dom` is `None` and `error` says why, beside the windows. Open the page in
Chromium to get one:
`c.exec("nohup chromium https://example.com >/dev/null 2>&1 &", desktop=True)`.
A password field's value is never read, and a computer made from an image built
before page context answers `error` saying so.

**An OpenAI `computer_call` runs as one request.** `input_batch()` takes 1 to 32
actions in OpenAI's own vocabulary — `click`, `double_click`, `move`, `drag`,
`scroll`, `keypress`, `type`, `wait` and `screenshot` — and runs them in order
on one input lane, so no other API input interleaves. It also takes the
platform's own `wait_for` check, below:

```python
done = c.input_batch(
    [
        {"type": "click", "x": 640, "y": 400, "button": "left"},
        {"type": "type", "text": "hello"},
        {"type": "keypress", "keys": ["enter"]},
    ]
)
print(f"{done.completed} actions")
# A `screenshot` action is only a marker (remove it for macOS, below).
png = c.screenshot(fresh=True)
```

The `openai` package's own action objects are taken as they are, so
`c.input_batch(call.actions)` forwards a `computer_call` unchanged. Each
action's shape is checked before anything is sent: an
unknown `type`, a missing field or one the action does not read raises
`ValueError`. A batch the platform refuses before any action runs (a
malformed one, a computer that is not running, the input lane busy) raises the
ordinary error for its status, and nothing happened. If the answer could not be
read at all (interrupted, empty, a proxy's page), the error keeps its status's
class, but `is_transient()` answers `False`: actions may have run. A batch that **stopped
part-way** raises `InputBatchError`: `e.result.completed` actions ran, and the
one at `e.result.failed_index` may have partly applied. Never send the same
batch again automatically, because that repeats what already ran. Take a fresh
screenshot and decide; `is_transient()` answers `False` for it. `context=True`
works as it does on a single action.

**Act and look in one request.** `screenshot=True` answers with the screen after
the batch as `done.screenshot` (a `ScreenshotInfo`), a fresh capture taken 700 ms
after the last action:

```python
done = c.input_batch(
    [{"type": "click", "x": 640, "y": 400, "button": "left"}],
    screenshot={"settle_ms": 500, "scale": 0.5},
)
png = done.screenshot.data if done.screenshot else None  # else done.screenshot_error says why
```

A mapping takes `settle_ms` (0 to 5000) and `screenshot()`'s `width`, `scale`,
`format` and `quality`. A batch that stops part-way carries its picture on
`e.result.screenshot`. It costs the rate limit what a batch and a screenshot
cost apart. A macOS computer answers only the full-size PNG.

**On a macOS computer, remove `screenshot` actions before sending.** One stops
the batch there with an `InputBatchError` after the actions before it ran. A
`wait_for` check, a `back` or `forward` button, text that is not ASCII, or a
fractional coordinate (outside a `drag` path) refuses the whole batch.
Coordinates outside the screen stop the batch when that action runs, rather than
being clamped. Drop the markers with
`actions = [a for a in call.actions if a.type != "screenshot"]`, and send the
rest only if any are left.

**A batch can wait for the screen.** A `wait_for` step holds the batch until a
condition is met, so it moves on when the screen has answered rather than after
a guessed `wait`:

```python
done = c.input_batch(
    [
        {"type": "click", "x": 640, "y": 400, "button": "left"},
        {"type": "wait_for", "until": "window_title", "contains": "Save As"},
        {"type": "type", "text": "report.csv"},
        {"type": "wait_for", "until": "screen_stable", "stable_ms": 500},
    ]
)
print(done.results[1].waited_ms)
```

`until` is `screen_changed` (the screen, or `region`, differs from just before
the previous action), `screen_stable` (unchanged for `stable_ms`, 100 to 10000,
default 500) or `window_title` (the focused window's title contains `contains`,
1 to 256 bytes, ignoring case; Linux computers). `region` is `{"x", "y", "width",
"height"}` for the two screen checks. `timeout_ms` is 0 to 30000, default 10000,
and 0 checks once. Anything else raises `ValueError` before anything is sent. A
batch's check timeouts and one-second waits together are at most 60 seconds. A
check that is not met stops the batch there as `InputBatchError` with status
400, whose `result.error` names the condition. That 400 is not final: take a
fresh screenshot and decide. Checks are only for batches. A macOS computer does
not support them and refuses the batch.

**Pass `fresh=True` whenever the image is feeding a decision.** A bare
`screenshot()` may be answered from a frame up to 1.5 seconds old. That is the
right trade for a thumbnail and the wrong one for a loop: a model shown the
screen from before its own click concludes the click missed and clicks again,
and the second one lands on whatever the first one opened.

`region`, `scale`, `format` and `quality` shape the picture: a crop, a smaller
image and a cheaper encoding, applied in that order to the same capture.
`region` is `(x, y, width, height)` in screen pixels, before any scaling, and
has to lie inside the screen (one past an edge is a 400 naming the screen size,
not a clipped picture). `scale` is greater than 0 and at most 1, and is not
given with `width`. `format` is `"png"` (the default) or `"jpeg"` (the default
with a width), and `quality` is 1 to 100 for a JPEG only. The value checks raise
`ValueError` before anything is sent. A cropped or scaled picture is in its own
pixel space: to click on something in it, divide its position by the scale and
add the region's `x` and `y` — (100, 50) in `corner` above is (200, 100) on the
screen. On a macOS computer none of this shaping applies: `width`, `region`,
`scale`, `format`, `quality` and `capture` are ignored and the answer is always
a PNG of the whole screen, so do not divide by a requested scale or add a region
offset; check `c.os == "macos"` first. A suspended macOS computer has no saved
picture, so every screenshot of one raises `ConflictError` with
`reason == "unavailable"`; `start()` it first. Any other suspended computer is
not woken by a screenshot either: it answers with the JPEG saved when it was
suspended, at most 640 pixels wide, even where a PNG is the default. The bytes
cannot tell you which you got — with `width` set a live capture is a JPEG too —
so when it matters call `c.screenshot_info(...)`, which takes the same arguments
and returns `ScreenshotInfo(data, content_type, suspended)`; `suspended` is the
platform's `X-GC-Frame: suspended` marker. It cannot shape that picture either: a
crop, a scale, `format="png"` or a quality raises `ConflictError` with
`reason == "unavailable"`, which does not clear by waiting.

**To crop the capture you measured, pass its `capture`.** A live picture's
`ScreenshotInfo` also has `capture`, the name of the capture it was cut from,
and `capture_size`, that capture's own `(width, height)` — the pixels a
`region` is measured in, whatever size the picture was shrunk to. Pass the name
back and the answer is cut from that capture and no other, so a crop worked out
on one answer lands on the same pixels even if the screen has changed since:

```python
seen = c.screenshot_info(64, fresh=True)  # small: the size is in the header
# Both are None from a platform that does not name its captures: without a
# name the crop would be cut from whatever capture is held, so stop here.
if seen.capture is None or seen.capture_size is None:
    raise RuntimeError("this platform does not name its screenshot captures")
w, h = seen.capture_size
top_left = c.screenshot(capture=seen.capture, region=(0, 0, w // 2, h // 2))
```

The platform holds only the newest capture of a computer, so the next one
replaces it — any screenshot 1.5 seconds later at the earliest, a fresh one at
once. A name it no longer holds raises `ConflictError` with
`reason == "stale_capture"`, never a crop of another picture: take a new
screenshot and use its name. `capture` is refused beside `fresh=True`. Needs a
platform that names its captures (OPL-5852); an older one sends no name, and
`capture` and `capture_size` are `None`.

A non-zero exit is returned, not raised — check `res.ok`.

The guest agent stops capturing a command's output at 16 MiB while the command
keeps producing it, so what comes back can be the first 16 MiB with nothing else
to say there was more. `res.truncated` is that signal, and it is worth checking
before parsing anything that could be large:

```python
res = c.exec("cat /var/log/syslog")
if res.truncated:
    ...  # redirect to a file inside the guest and fetch it instead
```

`res.ok` deliberately ignores truncation: a command that succeeded and produced
a lot of output still succeeded, and whether a short answer is acceptable depends
on what you were going to do with it.

### Launching GUI applications

By default `exec()` runs in the system context — as `root` on Linux, with no
`DISPLAY` and no `HOME` — which is right for installing packages and wrong for
anything with a window. The obvious call therefore does nothing:

```python
c.exec("firefox-esr https://example.com")  # no DISPLAY — dies, and exec() reports it
```

`desktop=True` runs the command in the logged-in desktop session instead, as the
desktop user with `DISPLAY`, `HOME` and `XAUTHORITY` set:

```python
c.exec("nohup firefox-esr https://example.com >/dev/null 2>&1 &", desktop=True)
```

Which browser to name depends on the image: the Debian-based ones have
`firefox-esr` (and Chromium), and the Omarchy one has only `chromium`. `open()`
below makes that choice for you.

The `nohup … &` is still yours to write. A GUI program does not exit on its own,
so a foreground launch blocks until `timeout` ends the wait and comes back as a
failure — having opened the window anyway, which is a confusing pair of outcomes.
Detach it and the call returns in well under a second.

### `open()`

Opening a URL is common enough, and has enough ways to get it subtly wrong, that
it has its own method:

```python
c.open("https://example.com")
```

That is `exec(desktop=True)` with the session, the detaching and the browser
already decided. It raises `MandalaError` when no browser was started — an image
with none of the three below, or any other non-zero exit — or when the wait timed
out, rather than returning a result that looks like success. A result that does come back describes the
launch, not the page: the browser was started, not that the URL resolved.
Screenshot it to see what loaded.

**How it picks a browser.** `open()` uses the first of `firefox-esr`, `firefox`
and `chromium` that the image has installed, rather than going through
`xdg-open` or one of the other portable wrappers. It cannot name one browser,
because the images do not share one: the Omarchy image has Chromium and no
Firefox. The lookup runs before the launch is detached, so an image with none of
them fails the call with `no browser (firefox-esr, firefox or chromium) on this
image`. The choice lives in one place: this method is the only thing that
decides which browser the guest opens, so if that changes, your code does not.
Which is most of the reason to call it rather than write the `exec()` yourself.

The URL is shell-quoted, so one containing `&` or `;` stays a URL. One starting
with `-` is refused rather than escaped: quoting stops the *shell* reading it as
a flag, nothing stops the *browser* doing so, and no real URL starts with a dash.

**Windows and macOS do not support this yet**, and neither supports `open()`, a
`desktop=True` exec underneath. On Windows `exec()` runs as
`NT AUTHORITY\SYSTEM` in session 0 while the desktop is session 1, and session 0
isolation means a GUI process started that way never reaches the screen.
`desktop=True` does not paper over it — the API rejects it with a clear message
rather than running the command somewhere nobody can see:

```
APIError: session "desktop" is not supported on Windows guests yet
```

Until that lands, drive the Windows desktop through `click()`, `type()` and
`key()` — open the browser from the taskbar the way a person would.

### Long-running commands

`exec()` waits, and `timeout` passing means *you* stopped waiting — the
command keeps running inside the guest, and its output and exit code are lost
with the request.

`timeout` must be a whole number of seconds from **1 through 600**, inclusive.
The SDK rejects invalid values with `ValueError` before sending a request. The
platform also rejects foreground waits above 600 seconds with HTTP 400 before
execution. Background commands started with `start_exec()` omit this timeout.

On a Windows computer the command must be a single line: one with a line break
followed by more text is refused with a 400 and nothing runs. Join commands with
`&` or `&&`, or upload a batch file and run it.

**A foreground request sends nothing until the command ends or `timeout` runs
out**, so a proxy between you and the platform may give up sooner. Its 504 or
524 is raised as `GatewayTimeoutError`.

The command also survives the request that abandoned it, so the call *after* a
`GatewayTimeoutError` commonly raises `ConflictError` — the guest agent is still
busy with the command that timed out. That is the first failure still happening,
not a second one.

Use `start_exec()` for anything that may take more than a minute or two. It
works on Linux computers only: Windows and macOS refuse a background command, so
there use `exec()` with a `timeout` that covers the work.

```python
import sys
import time

job = c.start_exec("apt-get install -y build-essential", cwd="/root")

while True:
    status = job.poll()
    if status.output_unreadable:
        raise RuntimeError("output was lost — this read consumed it")
    sys.stdout.buffer.write(status.stdout)
    if status.drained:
        break
    if not status.more:
        time.sleep(2)

print(status.exit_code)
```

Strictly better than backgrounding with `&`, which throws away both the exit
code and the output.

The read is a **cursor, not a buffer**: each `poll()` returns what has arrived
since the last one and advances the daemon's own offset. Output you receive and
drop is gone, and two pollers on one pid split the stream between them rather
than each seeing all of it — so keep one handle per command. `status.more`
means there is output waiting right now, which is why the loop above only sleeps
when it is clear.

**Write the bytes, not the per-chunk text.** A poll is cut at 1 MiB on a byte
offset, so a multi-byte character lands across two reads and decoding each one
on its own replaces both halves — the corruption the wire format exists to stop,
put back one layer up. Bytes join and text does not, so a loop assembling a log
appends `status.stdout` and decodes once at the end. `.stdout_text` is for a
whole output small enough to have arrived in one read.

**`drained` is about `more`, not about this read's output.** It says the command
stopped and nothing is queued; a chunk that could not be decoded is
`output_unreadable`, which is deliberately separate, because re-polling cannot
recover bytes the daemon's cursor has already passed. A loop that must not
continue past lost output checks that flag itself, as the one above does.

**Output is `bytes`, on both shapes.** `ExecResult.stdout`, `ExecResult.stderr`
and the same two on `ExecStatus` carry what the command printed, unmodified;
`.stdout_text`/`.stderr_text` decode UTF-8 with replacement when you want text.
The wire carries them base64 (`stdout_b64`, `stderr_b64`) because a JSON string
is UTF-8 by definition and a command's output is not — the fields that used to
carry the bytes directly rewrote everything else into `U+FFFD`, and not only for
tarballs: a poll is cut at 1 MiB on a byte offset, so an ordinary text log longer
than that had a character split across the cut and both halves destroyed. The
offsets count decoded bytes, which is what makes them line up across polls;
`len(status.stdout)` is the number they are counting, not the length of the
base64 that carried it.

**`output_unreadable` is worth checking before you believe an empty output.**
It is set when the platform sent output this client could not read — a field
that would not decode, or a body still in the pre-rename shape, which is what a
host answers with until its own daemon is redeployed. Empty bytes stand in
either way, and on a `poll()` the difference cannot be recovered by asking
again: that read consumed the daemon's cursor.

**`output_unavailable` says no output is coming at all.** A command that was
already running when the service on the computer's host restarted still reports
`running`, `exited` and `exit_code`, but never its output again: every read has
empty streams and `status.output_unavailable == "daemon_restarted"`. Treat any
value there as "no output is coming". For a few seconds after the restart a
`poll()` can raise `ConflictError` with `reason == "contention"`, which
`is_transient()` calls worth retrying; a `ConflictError` with no `reason` is
final. `job.kill()` on such a command raises that final `ConflictError` while it
is still running, so stop it from inside the computer instead. Its
`status.command` is the platform's kept copy of the command line: at most the
first 1 KiB, with `status.command_truncated` set where it was cut, and empty if
the command started before the host was upgraded.

`job.kill()` stops the command and everything it started, and answers with its
final state including whatever it printed that you had not read — so it collects
the tail as well as ending the job. `job.pid` survives the process: a later run
can pick the command back up with `c.background_command(pid)`, which makes no
request until you poll it.

### Stable execution reads

Newer servers return `job.execution_id` from a background start. The value is a
canonical `exec_` followed by 32 lowercase hex digits. Older servers and handles
rebuilt with `background_command(pid)` have `None`, and so does an empty
`execution_id` in the reply; the SDK never discovers an ID
by consuming a poll. PID polling and killing keep their existing behavior and
can address a newer command after PID reuse.

Use the stable ID for metadata and independent byte readers:

```python
job = c.start_exec("printf 'hello'", cwd="/tmp")
execution_id = job.execution_id
if execution_id is None:
    raise RuntimeError("this start did not provide a stable execution ID")

observed = c.execution(execution_id)  # metadata only; no guest I/O
first = c.execution_output(execution_id, stdout_offset=0, stderr_offset=0, limit=65536)
second_reader = c.execution_output(execution_id, stdout_offset=0, stderr_offset=0)
next_part = c.execution_output(
    execution_id,
    stdout_offset=first.stdout_offset,
    stderr_offset=first.stderr_offset,
)
# Each reader owns both offsets. Interpret bytes only after assembling them,
# or use a streaming text decoder when UTF-8 characters cross read boundaries.
```

`AsyncComputer` offers the same methods with `await`. Each method makes one
read by default; opt-in transport retries can repeat an interrupted read with
the same offsets. There is no resume, command replay, polling loop or legacy
fallback. Metadata returns `ExecutionMetadata`: the last observed `running`,
`exited` or `lost` state. Only `exited` includes `ended_at` and a signed
`exit_code`; `lost` proves no outcome, and `running` does not prove the computer
is awake. A zero exit code does not prove the task achieved its goal.

A command that was already running when the service on the computer's host
restarted keeps its `execution_id`. `execution()` still reports its status,
exit code and end time, with `observed.output_unavailable == "daemon_restarted"`,
and `execution_output()` for it raises a final `ConflictError` with
`code == "output_unavailable"` that no retry changes; treat any
`output_unavailable` value as "no output is coming". For a few seconds after the
restart both reads can raise `ConflictError` with `reason == "contention"`,
which `is_transient()` calls worth retrying; once the computer has stopped
answering about the command for five minutes they raise a `ConflictError` with
no `reason`, which is final.

`execution_output()` returns `ExecutionOutput` with exact `stdout`/`stderr`
bytes, independent next offsets, and separate `stdout_more`/`stderr_more` flags.
False means EOF at this read, not completion or a promise that no more bytes will
arrive. An offset beyond the current file length returns no bytes at that same
position. Both offsets are required integers; booleans are refused. `limit` is
65,536 bytes per stream by default, from 1 through 1,048,576, and each offset plus
limit must be at most 9,007,199,254,740,991. Malformed arguments raise `ValueError`
before I/O. Malformed response identities, binary encoding or cursor evidence
raise `MandalaError`, without silently substituting empty output.

The separate `diagnostic` bytes contain wrapper stderr followed by wrapper stdout,
repeat on every output read, and advance neither stream. They are bounded to
65,536 bytes; `diagnostic_truncated` reports an incomplete capture. These reads
neither move the legacy poll cursor nor consume its diagnostic.

Output reads perform guest I/O and belong in an explicit output flow, never a
passive Activities view. Files are volatile and guest-mutable; independent
readers do not get an immutable snapshot. Suspended computers or missing logs
return an error. Handles live in daemon memory; observed exits expire after ten
minutes, and restart, deletion, reassignment or PID replacement can invalidate
them sooner. These volatile methods do not retain output or artifacts. Use the
explicit retained methods below when an immutable version is needed.

### Retained results and artifacts

These methods use explicit immutable versions. Capture is optional and can fail
independently of the command. A ready version or matching digest describes stored
bytes, not task success or complete original output. Objects share storage
limits, and `expires_at` is the latest one is kept: when the shared store is
full, an account holding more than its share can lose its oldest objects sooner
(audit log action `result.evicted`), so download what you must keep. Unavailable,
expired, removed, deleted or foreign objects raise an error.

```python
# One explicit capture of existing background output. No polling or replay.
retained = c.retain_execution_output(
    job.execution_id, max_bytes_per_stream=1024 * 1024, retention_seconds=86400
)
metadata = c.result(retained.result_id)
page = c.result_output(retained.result_id, stream="stdout", offset=0, limit=65536)
print(page.data)  # exact bytes, including invalid UTF-8
# Use page.next_offset for this reader's next explicit request.
c.delete_result(retained.result_id)

# Opt in on a synchronous command; no second execution is started for capture.
result = c.exec("make", retain_output={"max_bytes_per_stream": 1048576})
if result.result_id is not None:
    metadata = c.result(result.result_id)  # explicit metadata read
elif result.retained_output == "unavailable":
    ...  # asked for, and no retained result was published
    # retained_output_reason says when a limit is why: "computer_quota" or
    # "account_quota" (clears when objects expire or are deleted, or within a
    # few seconds just after a failed capture or publish) or
    # "capacity" (clears by itself).

# What the computer holds, and how full its and the account's quotas are.
listing = c.results()
for entry in listing.results:
    print(entry.result_id, entry.kind, entry.bytes, entry.expires_at)
print(listing.usage.computer.objects, "of", listing.usage.computer.max_objects)
```

`retain_execution_output()` makes one POST and reads guest output explicitly.
`results()` lists the computer's published, unexpired results, oldest first,
complete in one answer, with `usage.computer` and `usage.account`; it is the way
to find ids to delete once a full quota refuses a capture.
`result()`, `result_output()` and `delete_result()` each make one retained request
without guest I/O or waking a computer. Results use `res_` IDs, distinct from
volatile `exec_` handles. Reads can use the optional transport retry policy;
mutations remain single attempts. No tail, legacy PID lookup or output fallback
occurs. A lost or malformed capture response leaves publication
unconfirmed; the server may already have committed it. Do not replay a command
or repeat a capture automatically to repair that uncertainty.

`result()` returns the finite frozen `BackgroundResult` or `SynchronousResult`
variant of `RetainedResult`. Both carry scope, capture/expiry timestamps, stream
byte counts and SHA-256 digests. Background versions carry their execution ID,
last observed running/exited evidence and a separate wrapper diagnostic.
Synchronous versions have no execution ID or diagnostic; they preserve signed
exit evidence, exact source-response byte counts and `upstream_truncated`
separately from retained-prefix truncation. Unknown versions or inconsistent
identity/evidence raise `MandalaError` rather than an empty successful result.

`ResultOutput` has `result_id`, `stream`, `offset`, `next_offset`, `eof` and exact
`data: bytes`. Stream is stdout, stderr or diagnostic; offset is required and
nonnegative. Limit is 1..65536 bytes, default 65536, and offset plus limit must
fit a safe integer (9007199254740991). Readers share no cursor. EOF describes
this immutable retained prefix; it does not establish task completion or mean
that all original output was captured. Reading a synchronous diagnostic raises
`ConflictError` (409); it is not an empty diagnostic. A page does not claim to
verify the whole stream's hash.

`retain_output` is keyword-only on `exec()`: absent/False omits the wire option;
True or a strict `RetainOutputOptions` object enables it. The two options are
`max_bytes_per_stream` (1..4 MiB, default 1 MiB) and `retention_seconds`
(1..604800 seconds, default 86400). Wrapper diagnostic capture is capped at
64 KiB. Invalid options fail before execution. `start_exec()`, readiness and
`open()` do not gain a retention option. The optional `ExecResult.result_id` is
keyword-only and excluded from positional matching, equality and hashing;
missing or malformed optional identity does not change the command's outcome.

Artifact publication requires an exact path, expected size and SHA-256 supplied
by the caller. The SDK does not discover, read or hash guest files to prepare a
nomination. Accepted absolute Linux, Windows drive and UNC paths are preserved
byte-for-byte; the server checks the computer's actual OS.

For this example, the producing step has already written `/tmp/report.bin` as
exactly `b"abc"` (three bytes, no newline). Its size and digest below are known
constants; no guest read or hash is performed to discover them.

```python
artifact = c.publish_artifact(
    "/tmp/report.bin",
    expected_size=3,
    expected_sha256="ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad",
    # execution_id=job.execution_id,  # optional caller-selected association
    max_bytes=8 * 1024 * 1024,
    retention_seconds=86400,
)
metadata = c.artifact(artifact.artifact_id)
content = c.download_artifact(artifact.artifact_id, max_bytes=8 * 1024 * 1024)
c.delete_artifact(artifact.artifact_id)
```

`publish_artifact()` makes one explicit guest capture POST. `artifact()` and
`delete_artifact()` each make one retained request. `artifacts()` lists the
computer's published, unexpired artifacts the same way `results()` lists results. The finite `Artifact` model
contains the `art_` ID, computer/workspace, creation/expiry, size, digest and
nullable `execution_association`; a caller-selected execution association does
not prove that execution produced the file. Artifacts have no public account ID
or version field.

`download_artifact()` first reads metadata, then downloads the whole binary
from the fixed download route. Each GET is a single attempt by default; the
optional transport retry policy may repeat an interrupted GET from the beginning. It refuses metadata larger than the
independent download cap before transfer. It returns `bytes` only after complete
size and SHA-256 verification, including for empty artifacts. It never requests
Range, follows redirects/Location, returns an unverified prefix, writes a local
file, or falls back to guest reads. A change/deletion/revocation between requests,
short/oversized body, digest mismatch or cancellation returns no successful
content. Publication `max_bytes` and download `max_bytes` are separate caps:
both default to 8 MiB and permit 1..64 MiB; expected artifact size permits zero.
A larger download cap does not enlarge a stored artifact or trigger capture.
Both delete methods return None on 204; repeating a deletion truthfully raises
`NotFoundError` rather than claiming another deletion succeeded.

All eight methods have matching `AsyncComputer` coroutines with `await`. Async
task cancellation closes active responses and prevents follow-on requests.
Metadata success bodies are bounded to 8 KiB for results and 4 KiB for artifacts;
new retained error bodies are bounded too. Capture and whole-download calls
widen read/write phases to at least 90 seconds, preserving longer or unlimited
caller-owned client settings. These are **httpx phase/inactivity timeouts, not a
total wall-clock deadline**; a slow stream can outlast that allowance. The usual
sync exec timeout calculation remains unchanged.

### What is on the desktop

A screenshot says what the desktop looks like; `windows()` says what any of it
*is*. That is how a browser that failed to launch is told apart from one that
has not painted yet, without asking a model to find it in a PNG.

```python
for w in c.windows():
    print(w.id, w.wm_class, w.title, w.width, w.height, w.focused, w.visible)

firefox = next(w for w in c.windows() if w.wm_class == "Navigator" and w.visible)
c.window_action(firefox.id, "focus")
c.window_action(firefox.id, "move", x=0, y=0)
c.window_action(firefox.id, "resize", width=1280, height=760)
```

A move takes whole `x` and `y` from -32768 to 32767, and a resize whole `width`
and `height` from 1 to 32767 (the signed 16-bit range X11 holds); anything else
is a `ValueError` before any request.

Match on `wm_class`, not `title`: the class is the application and is stable,
the title is whatever page it happens to be showing.

Check `visible` before treating `x`/`y` as somewhere to click. It is the only
thing that separates a minimised window from one on the screen: a minimised
window stays on the list, keeps the coordinates it had and can still be the
`focused` one, so clicking where it says it is sends the click to whatever is
actually in front. An answer the client cannot read counts as not visible —
a window skipped, rather than a click somewhere nobody asked for.

`pid` is the guest process that owns the window, or `None` where the window did
not say — `None` rather than `0`, because a guest may legitimately advertise
`_NET_WM_PID` 0. It does *not* identify the window: `xfce4-terminal` and every
browser back several windows with one process, so killing this pid takes windows
you never asked about.

`x`, `y`, `width` and `height` are `None` on the same rule and for a sharper
reason: `0` is a place a window really is — the top-left corner — so a
coordinate this client could not read must not come back as one. All four are
sent on every window, so `None` means something is already wrong, and `w.x or 0`
is the wrong repair: there is no fallback for a place. A listing carrying a
window with **no `id`** is refused outright rather than handed back, because
every window action takes that id and a row without one names nothing you can
act on.

Prefer `focus` over `raise`. Raising without focusing gives a window that is
visibly in front and silently not receiving keystrokes — which in a screenshot
looks exactly like one that is.

The result is the window *as it now is*, not an acknowledgement. Believe it
rather than the request: the window manager places the frame and applications
snap to their own increments, so a move to (300, 200) routinely lands at
(305, 229).

`close` asks the application to close the window, as its close button does, so it
may ask whether to save. `res.gone` is `True` once the window has closed. If
`res.window` is still set, the window was still open: take a screenshot, as it
may be showing a save prompt. A `NotFoundError` saying the window is no longer on
the desktop, after a `close`, means it has closed.

`include_all=True` keeps the desktop's own furniture — panels, docks, the
wallpaper window. Off by default because a stock guest showing one terminal has
five windows, four of which are not applications. Linux only.

### The clipboard

The desktop's `CLIPBOARD` selection — what Ctrl-C writes and Ctrl-V pastes —
read and written from outside the guest. It needs nothing of the *hardware*:
no cold boot, no permission from a browser. On a Linux guest what it does need
is the desktop's clipboard tool in the guest — `xclip` on an X11 image, or
`wl-clipboard` (`wl-paste`/`wl-copy`) on a Wayland one such as Omarchy, and
`c.desktop` says which — and every current image carries the tool its desktop
needs. So in practice this is the road that works on every Linux and Windows
computer, and where it is not, the refusal says so. (The other road is RFB
extended cut text over the desktop socket, which is live and conditional; see
[Showing somebody the desktop](#showing-somebody-the-desktop).)

Windows guests are served too, through the desktop session of the account
signed in there: with nobody signed in to the desktop the request answers 409,
and a session that does not run it in time answers 409 with no `reason`, which
may clear on a bounded retry. `paste()` writes the clipboard the same way, so
the same holds for it.

macOS computers do not support this: `clipboard()` and `set_clipboard()` raise
`ConflictError` with `reason` `unsupported_on_macos`, and `paste()` is refused
with a 422 and the same `reason`. None of these clears, so do not retry; use
`type()` to enter text (printable ASCII, newlines and tabs on a Mac).

```python
c.set_clipboard("https://mandala.computer")
c.key("ctrl", "v")  # into whatever has focus

on_clipboard = c.clipboard()  # "" is an empty clipboard
```

`set_clipboard()` takes at most 64 KiB of UTF-8; `clipboard()` returns at most
128 KiB. They are different bounds on different channels, and the read is
**refused rather than truncated** past its own — half a password is not less of
an answer, it is a wrong one that looks completely normal. Empty text clears the
clipboard; a NUL is refused here, before the request goes out.

The platform confirms the write by reading the selection back before it
answers, so `set_clipboard()` returning means the desktop is *holding* the text
rather than that a command ran.

**Not every `ConflictError` here is worth retrying.** Classified refusals carry
an `APIError.reason`: `contention` and `starting` clear on their own, while
`unavailable`, `unsupported` and `running` require a different action, and
`unsupported_on_macos` never clears. `is_transient()` therefore answers `True`
for the first pair and `False` for the rest. A response classified as
`unavailable` requires starting the computer or otherwise restoring access, and
one classified as `running` requires stopping it, rather than retrying
unchanged. Read the returned reason: being suspended alone does not determine
the classification. A response with no recognised reason is unclassified, and
`is_transient()` answers `False` for it: read the computer's state before
deciding to retry, and keep any retry loop of your own bounded.

Two others worth knowing. A **400** here never clears: a computer whose image lacks
its desktop's clipboard tool (`xclip` on X11, `wl-clipboard` on Wayland) is
refused permanently, and the refusal names the tool — install that tool in the
guest, or create a new computer from an image that includes it. And an over-cap read raises `FileTooLargeError`, whose
usual remedy does not apply: there is no `Range` on a selection, so the text is
either under 128 KiB or out of reach.

The two differ on one thing worth knowing: `set_clipboard()` **resumes a
suspended computer**, because putting text on a clipboard is the first half of
pasting it and that is somebody working on the machine. `clipboard()` does not
— what somebody copied is not worth waking a machine for — so reading a
suspended computer is a 409 rather than a start you did not ask for.

A read failure raises; an empty clipboard is `""`. That is the distinction the
`exec` recipe these replace could not make.

#### What these replace

Before these endpoints existed the only road was a recipe over `exec` with
`desktop=True`. Do not go back to it.
`exec` runs a **login shell**, so the desktop user's profile is sourced and
anything it prints lands on the same stdout as your command's output, ahead of
it. That is wanted when you asked to run a command the way the user would, and
fatal when you are reading a value: an `echo` in the guest's `.profile`
corrupts the answer and a deliberate one forges it. No framing you add fixes
that — a profile that prints your frame owns everything after it. The clipboard
endpoints do not share that stream.

The write was worse. An X selection belongs to a live process, so the holder
had to outlive the exec under `setsid` and have its output redirected, or the
resident `xclip` held the pipe the guest agent reads and the call ran to its
full timeout before answering. The text had to travel base64 and quoted, since
an apostrophe would otherwise end the shell word. And because being granted a
selection is asynchronous, the result had to be polled for in a loop bounded in
*attempts* — each one an extra exec — rather than trusted. `set_clipboard()`
does all of it in one call.

### Letting the platform drive

`agent()` hands the whole loop to the platform: it screenshots, asks a model
what to do, does it, and repeats, until the task is done or it runs out of
steps. The point is that ten clicks stop being ten images in your context.

```python
import os

key = os.environ["ANTHROPIC_API_KEY"]  # your own; see below

result = c.agent("Open the settings and turn on dark mode.", model_key=key)
print(result.text)
if not result.finished:
    print(f"did not finish: {result.stop}")
```

**It runs on your own Anthropic or OpenAI key**, passed as `model_key` and sent on that
one request as `X-Model-Key`. The platform never stores one, never bills you for
it, and spends none of your Mandala AI credits — so the key is a per-call
argument rather than something the client holds.

**Or leave `model_key` out, and the run spends your account's Mandala AI
credits** where the account is eligible (a plan, a supported billing country,
funded runs enabled, and enough credit for the first model call: about $0.03 on
`claude-sonnet-5-5` or $0.06 on `claude-opus-5-5` with a short prompt, more with
a long one). A funded run is Anthropic only, on the platform's own system prompt
and tools: `claude-sonnet-5-5` by default, `claude-opus-5-5` the other choice. A
custom `system`, another model or `provider="openai"` needs your own key. A
blank `model_key` is refused rather than dropped, and so is leaving it out on a
client whose own `http_client` sends `X-Model-Key` by default — httpx would put
that key on the request, and the run would not be the funded one asked for.

```python
result = c.agent("Open the settings and turn on dark mode.", max_cost_usd=1.0)
print(f"{result.stop}, ${result.cost_usd:.2f}")
```

`max_cost_usd` (0.25 to 20 dollars; the platform's default is 2) is the run's
budget. Each model call reserves its estimated input and longest answer, at
least $0.25, or all that remains of your credits or of `max_cost_usd` when that
is less, and settles at the platform's rate for what it used. Its answer is
limited to what the reservation covers, and a call that does not fit is not
sent: the run then ends with `stop == "max_cost"` or, when it is the credits
that ran short, `stop == "credits_exhausted"`. Neither raises, and with either
`result.text` may be cut short. A prompt or conversation history too long to fit
under the budget ends the run with `max_cost` before the first step, with
nothing spent. A completed call is charged in full, so `result.cost_usd` can
still end over the budget, for example when a fallback model is billed too.
Every step reports `step.cost_usd` — the run's total so far, not that step's
own, so never sum them — and `step.credits_remaining_usd`, the account's
available credits after that call, which can go negative after an overrun.
A run the credits cannot *start* raises `InsufficientCreditsError` from
`agent()` and `agent_once()`, whose `top_up_url` is the billing page to add more
on, as an absolute link. `agent_stream()` raises it too when the credits do not
cover the prompt. The check before the start counts the prompt only, so when
they do not cover the conversation history (`messages` or `thread_id`), the
stream opens and yields an `AgentFailed` with `status` 402 and `top_up_url`
instead. Nothing is spent either way. A funded run's model provider failing
reaches you as a plain `APIError` saying "Mandala AI is unavailable", whatever
the provider's status, rather than as the class that would blame your key or the
computer. On a run with your own key every cost field is `None`.
`client.credits.read()` is the ledger these runs spend; see
[AI credits](#ai-credits).

Select `model="gpt-6.1-sol"` with `model_key=os.environ["OPENAI_API_KEY"]`
for the hosted OpenAI Responses driver. `provider="openai"` also selects that
default when `model` is omitted. Provider is inferred from recognized model
names; custom names require `provider="openai"` or `provider="anthropic"`.
Omitting both keeps the Anthropic default. These BYOK calls use the matching
provider key; OpenAI does not use Mandala-funded credits. OpenAI continuations
are stored by OpenAI; the task, screenshots and tool results go to that provider.
An OpenAI action batch must fit the remaining step and API budget before it
starts. A partial batch failure stops the run without replaying input.

All agent runs have a fixed 60-minute wall-clock limit. Reaching it ends the
run with `stop: "time_limit"`, preserving the work already done. A background
status of `completed` means the loop ended; only `stop: "end_turn"` means the
task finished. Background runs accept 1–500 steps (default 20); foreground
sync, streaming and chat runs accept 1–100 (default 20).

`max_steps` bounds the loop, and bounds your model spend only loosely. A
step is one **action on the desktop**, not one exchange with the model, and the
two do not line up in either direction: one model reply may ask for several
actions and spends a step on each, while a reply that asks for none — or a
paused turn, resubmitted — costs tokens and no step at all. Nor does every step
take a screenshot; a `bash` call or a cursor read does not. Size the run from
this; size the bill from your own key. It defaults to 20 and is a whole number
up to 100 for foreground runs, or 500 for background runs — the platform's ceiling, which the SDK refuses past rather than
spending a round trip to be told.

**The computer must already be running.** This route will not start one for you:
starting consumes running capacity, and it is not a decision to make on your behalf because
you sent a prompt. A stopped or suspended computer is a `ConflictError`, and so
is one another run is already driving.

**During a platform update, new runs are refused for a few minutes.** The
calls that start a run — `agent()`, `agent_stream()`, `agent_once()`,
`start_agent_run()` and `agent_runs.start()` — raise `UnavailableError` (503)
with `reason == "draining"` and a `retry_after` (30 seconds today). The refusal
comes before anything starts: nothing ran, nothing was charged, and runs already
going are not affected. So `is_transient()` answers `True` for it, and a client
constructed with `retries={"idempotent": n}` sends the same call again itself
after the wait — up to `n` more times, with each wait capped as for a read (see
[Optional retries for reads](#optional-retries-for-reads)). Without `retries` it
is raised, and sending the same call again after `retry_after` is safe.

A run is minutes of clicking, so `agent_stream()` reports as it goes — something
that says nothing until it is over cannot be told from a hang:

```python
import mandala_computer as mc

for event in c.agent_stream("Find the cheapest flight to Lisbon", model_key=key):
    match event:
        case mc.AgentStepEvent(step):
            print(f"{step.n}. {step.detail}")
        case mc.AgentText(text):
            print(text)
        case mc.AgentDone(result):
            print(f"{result.stop} after {result.steps} steps")
```

`agent()` is that loop waited out, and it streams underneath for the same
reason: it is the same request either way, and the streaming one is the request
a proxy between you and the platform will not close for being quiet. Use
`agent_once()` — one non-streaming request — only if you cannot use a stream at
all. Its result also carries `result.steps_taken`, every step the run took; a
streamed result leaves it empty, because each step already arrived as an
`AgentStepEvent`.

**A run that ends unfinished does not raise.** Every stop reason but
`end_turn` leaves real work on the desktop, and raising would throw away the
only account of what was done to the machine. Check `result.finished`, which is
`stop == "end_turn"` and nothing else — including for a stop reason added after
this SDK was written. The others the platform documents:

| `result.stop` | Why the run ended |
| --- | --- |
| `end_turn` | The model finished. The only one that means the task is done. |
| `max_steps` | The run reached `max_steps`. |
| `time_limit` | The run reached its fixed 60-minute wall-clock limit. |
| `rate_limited` | The account's API rate budget ran out mid-run. |
| `refusal` | The model declined. |
| `pause_turn` | The model kept pausing its turn. |
| `credits_exhausted` | A funded run's AI credits were unavailable, or did not cover the next model call or a full answer. `text` may be cut short. |
| `max_cost` | The same, for what was left under `max_cost_usd`. With no steps, the prompt or history may not have fit under the cap; `cost_usd` says whether a model call was charged. |
| `incomplete` | OpenAI left its response unfinished. |
| `safety_check` | OpenAI wants an action approved before it goes on. |

The model can give a stop reason of its own too, such as `max_tokens`, which is
why `stop` is a string and not an enum. What *does* raise is a failure the platform reports
mid-run, as whatever class its status deserves: a bad model key comes back as an
`AuthenticationError`, not as something your handler cannot classify. A 402
carrying `top_up_url` is a funded run your AI credits could not start
(`InsufficientCreditsError`). One whose message starts with `model API: ` is the
model provider's billing refusal for the account behind `model_key`
(`ModelProviderError`). One with neither, on an OpenAI run, is your Mandala plan
or pay-as-you-go balance refusing to resume a computer that was suspended during
the run (`PlanLimitError`), and its message names the limit.

That raise carries the run with it. `e.agent` holds what the loop had already
spent on your model key and the steps it had already taken, so a failure at step
eight stays an account of eight steps rather than only a message — the spend is
on a key the platform never meters, and the clicks are still on the desktop.
`agent_stream()` hands the same record over as an `AgentFailed` event.

`agent_once()` can be stopped the same way, and it arrives differently. The
platform rechecks the credential, the role and the account's standing before
each further model call and before each tool, so a key revoked, a role dropped
or an account suspended mid-run ends that one request with a 401 or a 403 with
reason `revoked` rather than with a body — after steps that already ran on the
desktop and already cost model tokens. The model API can end the run too, and
its status is relayed as it came, about the
account behind `model_key`: 402 `billing_error` (`ModelProviderError`; the other
402s are as above), 504
`timeout_error` (a plain `APIError`, not `GatewayTimeoutError`: the platform
answered, with the run's usage and steps), 529 `overloaded_error`; a 403 without reason `revoked` may be
its `permission_error`. Where the refusal says how far the run got, `e.agent`
carries it there too. A `revoked` refusal or a 402 is not a reason to send the
request again: the credential, the role, the plan, the credits or the model
account's billing has to change first, and `is_transient()` answers `False` for
them. It answers `False` too, whatever the status or `reason`, for any failure
that ends a run after it has taken a step: sending the prompt again would repeat
the steps already on the desktop.

`agent_once()` is sent nothing until the run ends, so your HTTP client or a
proxy on the way may give up first. The dropped connection stops the run where
it was, and its usage and steps are lost with the response, so `e.agent` is
`None`. Use `agent()` or `agent_stream()` for anything that may take more than a
minute or two.

```python
import mandala_computer as mc

try:
    c.agent("Book the flight", model_key=key)
except mc.MandalaError as e:
    if e.agent:
        print(f"{len(e.agent.steps)} steps, {e.agent.usage.input_tokens} tokens in")
```

Every step spends your Mandala rate budget too — the same budget your own calls
draw on, at the same price, because a click through here costs what a click plus
a screenshot costs anywhere. A run that exhausts it stops where it is and ends
`rate_limited` rather than failing.

Events this SDK does not model are skipped rather than raised on, so the
platform adding an event type does not break your loop. A bare `break` does not
close an async iterator, and immediate cleanup of a sync generator is not
portable across Python implementations. To stop a run early, wrap the iterator
in `contextlib.closing()` (sync) or `contextlib.aclosing()` (async); leaving that
context closes the HTTP stream and stops the run.

#### Threads: carrying on a conversation

A run is kept. Unless you send `store=False`, a run that acted on the desktop,
or finished with an answer, is kept as one exchange — the prompt, and how the
run answered it — in a **thread** on that computer, and `result.thread_id`
names it. Send it with the next prompt and the model is given the thread's
earlier turns, told they are done, and acts only on the new one:

```python
first = c.agent("Open the settings.", model_key=key)
then = c.agent("Now turn on dark mode.", model_key=key, thread_id=first.thread_id)
```

A failed run that had acted, or that was continuing a thread, names it too, as
`e.thread_id` on the exception (and `thread_id` on the `AgentFailed` event), so
the conversation can go on from the failure. A run refused before it did
anything keeps nothing.

- `thread_id` is `thr_` and 24 lowercase hex characters; anything else is
  refused before the request is sent. A thread of another computer, or a full
  one (100 turns), is a `ConflictError`, and one this key cannot see a
  `NotFoundError`.
- `messages=[{"role": "user" | "assistant", "content": "..."}, ...]` is the
  conversation so far for a caller that keeps its own — oldest first, without
  this prompt (`mc.AgentMessage` is its type). A new thread starts with it. It
  cannot be sent with `thread_id`: a thread already holds its conversation.
- `store=False` keeps nothing, and cannot be sent with `thread_id`.

All three work on `agent()`, `agent_stream()` and `agent_once()`, sync and
async. `client.agent_threads` reads them back:

```python
page = client.agent_threads.list(computer_id=c.id)  # most recently used first
for t in page.threads:
    print(t.id, t.turns, t.title)
thread = client.agent_threads.get(page.threads[0].id)
for turn in thread.messages:
    print(turn.role, turn.stop or "", turn.text)
client.agent_threads.delete(thread.id)
```

`list` takes `computer_id`, `limit` (1 to 100; 20 by default) and `before`; for
the next page pass `page.next_before`, which is `None` on the last one. An
assistant turn's `stop` is how its run ended — any `result.stop`, or `error`,
`aborted` (stopped part way), `running` (still going) or `interrupted` (the
platform restarted under it); the last three are runs that may have done more
than they reported. An account keeps 1000 threads: a new one replaces the least
recently used that this key could delete, never one a schedule continues, and
when there is none the run is not kept and has no `thread_id`, so delete threads
you no longer need. A computer's threads are deleted with it, and a key confined
to a workspace sees only that workspace's. Viewers cannot read them: a prompt is
where private text ends up.

#### Background runs

`c.start_agent_run(prompt, ...)` gives the computer a job and walks away. It
takes `agent()`'s arguments (all but `store`: a background run is always kept,
so it can be read back) and returns an `AgentRun` once the run holds the
computer; it does not depend on the request staying open, unlike `agent_once()`.
`client.agent_runs.start(computer_id, prompt, ...)` does the same by id.

```python
run = c.start_agent_run("Rename every screenshot on the desktop by date.")
run = client.agent_runs.wait(run)  # polls to completed/failed/cancelled/interrupted
if run.finished:  # completed, and the model ended its turn
    print(run.result.text)
else:
    print(run.status, run.error, len(run.steps_taken), "steps")
```

`wait` defaults to a 65-minute local waiting budget, just past the server's
60-minute run limit, so a default wait sees even a full-length run end.
`wait(run, timeout=3900, poll=3)` returns the run however it ended and does not
raise for any ending — every one leaves real work on the desktop, and the run
is the account of it. A `TimeoutError` means the run is still going, not that it
stopped; `client.agent_runs.cancel(run.id)` stops it where it is, and answers
the run (unchanged, if it had already ended). A model call on your own key is
abandoned. A funded call already in flight is left to finish and is charged, so
`cost_usd` can still change: read the run again for the final cost. `get(run_id)` reads it as it
stands — status, `steps_taken`, `cost_usd` on a funded run, and once it has
ended its `result` (`completed`) or `error` (`failed`, `interrupted`), whose
`top_up_url` is an absolute link when a funded run ran out of credits.
`list(computer_id=..., status=..., limit=..., before=...)` pages newest first,
each run without its steps.

What refuses a run before it holds the computer is raised by the start, as
`agent()` raises it: `NotFoundError` for an unknown computer or thread,
`ConflictError` for a computer that is not running, is already driven or is
changing workspace, `InsufficientCreditsError` for a funded run whose prompt the
credits cannot cover. Everything after that ends the run as `failed`, including
credits that cover the prompt but not the conversation history (`messages` or
`thread_id`): `run.error` then has `status` 402 and `top_up_url`, and nothing
was spent. A history that does not fit under `max_cost_usd` ends the run
`completed` with `stop` `"max_cost"` and no steps instead, even when the credits
are also too low. A run the platform was executing when it restarted is
`interrupted` and is not resumed, and `run.thread_id` names the thread the run is
kept in once it has something in it. The start is not retried: a start whose
answer was lost may have started a run, so list the computer's runs before
sending it again. The one exception is the refusal during a platform update
(`reason == "draining"`, above), which says nothing started; a client with
`retries` sends that start again itself.

The screenshot each step returns is kept with the run for up to seven days, so
the run can be replayed step by step on the computer's Activities tab in the
dashboard; no method here returns them. Storage limits apply: older screenshots
can be removed sooner, and a new one may not be kept. They show whatever was on
the screen, so treat them as being as sensitive as the desktop. They are deleted
with the run and with its computer. This applies to every background run,
scheduled ones included, and there is no option to turn it off.

#### Runs on a schedule

`client.agent_schedules` starts a background run on a timetable: at each time a
five-field `cron` expression names, in its `timezone`, a run starts on the
computer with the schedule's prompt.

```python
schedule = client.agent_schedules.create(
    "vm-1",
    "0 9 * * MON-FRI",
    "Check the overnight build and file a summary in ~/reports",
    timezone="America/New_York",
    max_steps=60,
)
read = client.agent_schedules.get(schedule.id)
print(read.next_fire_at, [(f.outcome, f.run_id) for f in read.recent_fires])
```

Scheduled runs spend the account's Mandala AI credits: nothing is there to send
a model key when one fires, so a schedule takes no `model_key` and no `system`.
A schedule acts as the API key that created it, or last changed it; a key that
expires, or is limited to specific computers, cannot make one. If that key is
deleted, or its holder can no longer start runs on the computer, the schedule
pauses (`paused_reason` `credential` or `authority`). It also pauses after five
fires in a row that could not start a run (`failing`), when the thread it
continues is deleted (`thread_deleted`), or when its cron matches no coming time
(`never_fires`), and stays paused until you `resume` it. A fire is skipped while
the previous run is still going or the computer is not running, and one the
platform could not send within five minutes of its time is `missed`, never sent
late. Each fire is in `recent_fires` with the `run_id` it started, read with
`client.agent_runs.get(run_id)`. `update(schedule_id, ...)` changes any field
(`thread_id=None` and `name=None` clear one); `pause` and `resume` are that with
`paused`; `list(computer_id=..., limit=..., before=...)` pages like the runs;
`delete` stops it for good. `AsyncClient.agent_schedules` is the same, awaited.

From a shell, `mandala-py agent schedules create PROMPT --computer dev --cron
'0 9 * * MON-FRI'` makes one (with `--timezone`, `--model`, `--max-steps`,
`--max-cost-usd`, `--thread`, `--name` and `--paused`); `list`, `get`,
`update` (only the flags given; `--no-thread` and `--no-name` clear those),
`pause`, `resume` and `delete --yes` do the rest.

#### OpenAI-compatible computer agent

An existing OpenAI client can drive the same computer agent through
`POST https://app.mandala.computer/api/v1/chat/completions`. Install the separate
OpenAI library; this example is tested with `openai==3.14.1`:

```sh
pip install openai==3.14.1
```

Set these environment variables before running the Python example:

| Variable | Value |
| --- | --- |
| `MANDALA_API_KEY` | Your Mandala API key, used as the bearer credential. Requires member role or stronger and access within the key's account/workspace scope. |
| `MANDALA_COMPUTER_ID` | A computer accessible to that key and already running. This endpoint does not start it; another agent run can prevent access. |
| `ANTHROPIC_API_KEY` | Your separate Anthropic key, sent in `X-Model-Key`. Use the matching OpenAI key when selecting a GPT model. |
| `ANTHROPIC_MODEL` | An Anthropic model identifier available to your key and appropriate for computer use. It is passed through unchanged. |

The OpenAI library does not read Mandala's saved login profiles. Set
`MANDALA_API_KEY` explicitly even after `mandala login`; the saved credential
file does not contain your Anthropic key. OpenAI clients require a model, so
the example reads `ANTHROPIC_MODEL` instead of relying on the endpoint's default.

<!-- byok-openai-example:start -->
```python
import os
from openai import OpenAI

with OpenAI(
    api_key=os.environ["MANDALA_API_KEY"],
    base_url="https://app.mandala.computer/api/v1",
    max_retries=0,
) as client:
    completion = client.chat.completions.create(
        model=os.environ["ANTHROPIC_MODEL"],
        messages=[{"role": "user", "content": "Read the page title in the browser and report it."}],
        extra_headers={"X-Model-Key": os.environ["ANTHROPIC_API_KEY"]},
        extra_body={"computer_id": os.environ["MANDALA_COMPUTER_ID"], "max_steps": 5},
        stream=False,
    )
    print(completion.choices[0].message.content)
```
<!-- byok-openai-example:end -->

To use OpenAI inference with this same compatibility endpoint, set
`model="gpt-6.1-sol"` and send `OPENAI_API_KEY` in `X-Model-Key`. Provider is
inferred from the model; a custom model name additionally needs `provider` in
`extra_body`. The matching provider bills the model usage.

The printed text is the model's report, not a guarantee that the task finished.
Inspect the JSON response's optional `agent.stop` extension: `end_turn` means
finished. `choices[0].finish_reason == "stop"` alone is insufficient because
rate-budget exhaustion can also map to `stop`. Use this SDK's native `agent()`
and `result.finished` for typed detailed results. The response's `model` label
identifies the agent endpoint, not necessarily the requested provider model.

Python's `extra_body` places `computer_id` and `max_steps` at the top level of
the request JSON. `max_steps` bounds desktop actions, not tokens or spending.
Only the last user message supplies the task; system messages are concatenated.
The user and assistant messages before it are the conversation so far, given to
the model as turns it is told are done: each is clipped to 32,000 characters, and
the newest 64,000 characters are used. They are not read when the request names
a `thread_id`, whose own turns are the conversation instead. This is a
computer-agent compatibility endpoint, with no general promise of developer
messages, image inputs, tool-call conversations, the Responses API or other
OpenAI features.

Runs here are kept in [threads](#threads-carrying-on-a-conversation) as the
native route's are: unless you send `store: false`, a run that acted on the
desktop, or finished with an answer, is kept on that computer with its prompt.
`agent.thread_id` in the response names the thread (on the last chunk when
streaming, and `error.agent.thread_id` on a failed run); it is absent when
nothing was kept. Add `"thread_id": "thr_..."` to `extra_body` to continue that
conversation, or `"store": False` to keep nothing. The two cannot be sent
together.

`max_retries=0` prevents the OpenAI client from automatically replaying a
desktop task after a refusal or interrupted connection. A failed, aborted or
limited run may already have changed the desktop; inspect it before deciding
whether to try again. One refusal is the exception: during a platform update
the endpoint refuses new runs with HTTP 503, a `Retry-After` header and
`"reason": "draining"` in the JSON body, before anything starts, and the same
request is safe to send again once that wait is over.
Existing Mandala capacity limits and rate budgets apply,
and the selected provider bills model usage to your key. This does not add hosted inference,
included model credits.

Omitting `stream`, or setting `stream=False` as above, returns one JSON
completion. Explicit `stream=True` returns OpenAI-style SSE chunks with
keepalive comments and a final `[DONE]`, rather than the native SDK's named
events. The stream does not include the JSON response's full `agent`/usage
extension, only `agent.computer_id` and `agent.thread_id` on the last chunk when
the run was kept. Consume errors from the stream and close it on early exit;
errors can arrive after HTTP 200, and `[DONE]` does not prove task completion.

Early validation or authorization failures can have a string `error`; failed
runs can have a nested OpenAI-style `error` object. A 401 can concern either
credential. Use the error envelope, reason and request ID for context instead
of attributing a failure from its status alone.

### Claude's computer toolset

Anthropic's SDK runs the computer-use loop itself when its tool runner is
given a toolset driver, and this package ships one for a Mandala computer.
`MandalaComputerToolset` serves every action of `computer_toolset_20260801`,
so the loop, the prompt and the model stay yours, on your own key, and the
actions land on the computer. Use it instead of
[letting the platform drive](#letting-the-platform-drive) when you want to
choose the model, add your own tools, or approve actions as they happen.

```sh
pip install 'mandala-computer[anthropic]'   # anthropic 1.12 or newer
```

```python
import anthropic
from mandala_computer import Client
from mandala_computer.anthropic import MandalaComputerToolset

computer = Client().computers.get("vm-...")
# confirm is asked before every action. Approving all of them is a decision
# for a throwaway computer only.
with MandalaComputerToolset(computer, confirm=lambda context: True) as desktop:
    runner = anthropic.Anthropic().beta.messages.tool_runner(
        model="claude-opus-5-5",
        max_tokens=16000,
        tools=[desktop],
        messages=[{"role": "user", "content": "Open a terminal and run date"}],
    )
    for message in runner:
        for block in message.content:
            if block.type == "text":
                print(block.text)
# Leaving the block closes the toolset; the computer keeps running.
```

`AsyncMandalaComputerToolset` takes an `AsyncComputer` and works with
`anthropic.AsyncAnthropic()`; `confirm` may then be a plain or an `async`
callable.

- **`confirm` is required** by Anthropic's class, not by this one: a toolset
  that can type and press keys refuses to construct without a callable that
  approves each call, unless `configs` turns `type`, `key` and `hold_key` off.
  It receives the action's name and input, never the screen.
- **Screenshots are always fresh**, so a picture never predates the action it
  answers.
- **A screen too large for the model**, past 2576 pixels on its long edge or
  about 3.75 megapixels, is photographed smaller by the platform, and the
  model's points are scaled back up to the computer's own pixels. Every
  screenshot's size is read off the picture, not assumed, because a desktop
  resumed from a capture taken at another size can answer at that size until
  it is restarted.
- **A point outside the screenshot is refused**, not moved to the nearest
  edge. So is the first point after the screen changes size, with the new
  size in the refusal, because nothing in a call says which picture it was
  aimed at.
- **What the platform caps, the driver spans.** A `key` with `repeat` is pressed
  once per repeat, text longer than 400 characters is typed in pieces, and a
  `wait` of up to 300 seconds is waited in the platform's 30-second pieces. A
  `hold_key` is at most 30 seconds (10 on a macOS computer), because a hold
  cannot be split.
- **`zoom`** crops the platform's capture, in the capture's own pixels, and
  shrinks the crop to fit the model. It needs a screenshot first, because the
  region is a rectangle of one. Each zoom measures a fresh capture on the
  smallest picture the platform makes, since the capture need not be the size
  its computer reports, and cuts the crop from THAT capture by name, so a
  display that changes size in between cannot put it in the wrong place. A
  capture replaced before the crop arrives is measured again, up to three
  times. It needs screenshots that name their capture. A macOS computer's do
  not, so there every zoom is an error result and the model takes a screenshot
  instead.
- **On a macOS computer** (`computer.os == "macos"`) three actions differ.
  `zoom` always fails, so withhold it with
  `configs={"zoom": {"enabled": False}}` and the model does not spend turns on
  it. `hold_key` is at most 10 seconds. `type` takes printable ASCII, newlines
  and tabs only: any other character is refused, and in text longer than 400
  characters the pieces before it have already been typed, which the error
  result says.
- **A failure is an error result**, in the platform's own words, and the run
  goes on: the model reads it and adapts.

### Claude's browser toolset

`MandalaBrowserToolset` and `AsyncMandalaBrowserToolset` implement Anthropic's
`browser_toolset_20260801` over the computer's authenticated WSS CDP endpoint.
No SSH tunnel, local browser installation or Playwright dependency is needed.
Use a running Linux computer with Chromium and member-level API access.

```sh
pip install 'mandala-computer[anthropic]'
```

```python
import os
from urllib.parse import urlsplit
import anthropic
from anthropic.tools import ToolError
from mandala_computer import Client
from mandala_computer.anthropic import MandalaBrowserToolset


def allow_example(_context, url):
    parsed = urlsplit(url if "://" in url else "https://" + url)
    if parsed.scheme != "https" or parsed.hostname != "example.com":
        raise ToolError("This task may only visit https://example.com.")


with Client() as client:
    computer = client.computers.get("vm-...")
    with MandalaBrowserToolset(computer, url_policy=allow_example) as browser:
        runner = anthropic.Anthropic().beta.messages.tool_runner(
            model=os.environ["ANTHROPIC_MODEL"],
            max_tokens=16000,
            tools=[browser],
            messages=[{"role": "user", "content": "Open example.com and describe it."}],
        )
        for message in runner:
            print(message.content)
```

For async applications use `AsyncClient`, `AsyncMandalaBrowserToolset`,
`async with`, and `anthropic.AsyncAnthropic().beta.messages.tool_runner`.
Both `confirm` and `url_policy` can then be async callables. The synchronous
browser driver runs its CDP connection on a dedicated thread; request-policy
callbacks may run on worker threads, so do not depend on thread-local UI state.

The driver creates its own **1280 × 720, nonpersistent browser context**. It
starts on the first enabled action, has its own cookies and tabs, and never
adopts tabs from the desktop's managed profile. Keep it in a context manager
(or call `close`) even when the runner fails. Closing disposes its context and
revokes its capability; it does not stop Chromium or delete the computer.

- Without a session policy, the WSS grant expires **ten minutes after creation,
  including active sockets** (legacy behavior).
  Expiry, revocation, or connection loss ends this toolset's session. Create a
  new toolset for a fresh context; actions are never replayed automatically.
- `javascript_exec` is disabled by default. Explicitly enabling it requires
  `confirm`, enforced by Anthropic's base class. `confirm` can also approve or
  refuse ordinary navigation, input, and clicks. The policy example below
  limits destinations; it does not decide whether a form submission is safe.
- Uploads and downloads default to denied. Opt in with the remote file policy
  described below. A local Anthropic file policy does not authorize guest reads.
- The URL hook checks direct navigations and **intercepted HTTP(S) requests,
  including redirects**, while its CDP connection is active. Browser-level
  interception is installed before the toolset opens a page. Requests from
  its frames and workers are checked even
  when Chromium starts a sandboxed `srcdoc` frame before attaching the driver.
  Background checks identify the owning tab and have no tool call ID. Each
  intercepted request has one background check; an explicit navigation also
  has its existing preflight check. Allow by returning nothing; refuse by
  throwing `ToolError`. Callbacks must finish promptly.
- The hook steers the agent; it is **not network isolation**. Use guest egress
  controls for DNS/IP containment, WebSockets, WebRTC, WebTransport and browser
  traffic outside intercepted HTTP(S) requests. The policy does not decide
  whether a form submission to an allowed destination is safe.
- **Disconnect protection depends on the deployed backend and this connection's
  advertised capabilities.** A backend with the guardian capability reports
  `context_guard_version: 1` and a `protected_disconnects` list through the root
  CDP method `Mandala.getConnectionCapabilities`. `downstream` and `host_link`
  cover loss of the SDK connection or the host relay link while the connection
  guardian and its Chromium connection remain alive. Pending requests remain
  intercepted until this connection's temporary contexts are disposed. This SDK
  already requests temporary contexts with `disposeOnDetach: true`; no SDK opt-in
  is needed. Contexts belonging to other connections are not disposed.
  Backends without the guardian capability, and direct Chromium connections,
  lack this disconnect protection: a lost connection can release a held request
  before its context is removed.

  The toolset does not query or enforce these capability flags automatically.
  To inspect a raw CDP connection, send this command on that connection without
  a `sessionId`, and inspect the response's `protected_disconnects` list:

  ```json
  {"id":1,"method":"Mandala.getConnectionCapabilities"}
  ```

  An unsupported-method error means the capability is unavailable. A response
  describes only that connection, not a different toolset's connection. A
  successful connection, SDK version, or `context_guard_version` alone does not
  establish which failures are protected.
- **Additional protection for public HTTP(S) destinations.** On supported remote
  Linux computers, a connection that also lists both `guardian_exit` and
  `browser_link` in `protected_disconnects` prevents held HTTP(S) requests to
  public destinations from being delivered without policy approval when the
  guardian dies or loses its Chromium connection. This includes requests sent
  over an already-established HTTPS connection to the destination. It applies
  to this toolset's temporary context, not persistent, default, or other
  connections' contexts, nor a context configured with its own proxy settings.
  A computer with a [configured browser proxy](#a-proxy-for-the-browsers) or
  another browser proxy policy does not advertise this additional protection.
  Where it is not advertised, guardian death or loss of its Chromium connection
  can still release a held request. The SDK ends its session and ignores late
  policy results, but cannot prevent delivery outside the advertised protection.
- **Remaining limits and compatibility.** Local IP literals, localhost and
  dotless hostnames remain reachable subject to Chromium's local-network access
  checks, but are outside the additional disconnect protection. With this
  additional protection, other hostnames that resolve to a non-public address
  are refused before reaching the destination, even if the URL hook allows them;
  using a local IP literal does not gain disconnect protection. Changing a
  browser proxy policy does not apply it to an already-open protected context;
  close the toolset and create a new one. A request can still escape if
  Chromium's network service restarts and browser control is also lost before
  the context is disposed, or if a page or child control session detaches while
  the main connection remains healthy. Contexts with this additional protection
  use the computer's DNS resolver and TCP rather than Chromium's secure DNS or
  QUIC/HTTP3. WebSockets and non-HTTP(S) traffic such as WebRTC and WebTransport
  have no URL-hook disconnect guarantee. Use independent guest egress controls
  for network containment; this is **not network isolation**.
- **Cleanup can remain pending.** If context disposal cannot be confirmed, the
  connection and interception are retained while cleanup is pending, even with
  the additional protection. This occupies a connection slot and can stall
  intercepted HTTP requests in other browser contexts. Eventual cleanup is not
  guaranteed; the shared browser is not forcibly stopped as a fallback.
- Browser-level interception also briefly pauses other browser contexts' HTTP
  requests while their ownership is established. Positively identified foreign
  requests continue without invoking this toolset's policy. The driver may
  temporarily attach to a foreign page or iframe to read its frame tree; it does not
  initialize that page or install a URL policy there. Ownership records are
  bounded and retained for detached frames. If ownership cannot be established,
  or those limits are exhausted, the toolset requests disposal of its own
  context and awaits confirmation before explicitly disabling interception.
  This can end an otherwise healthy toolset when another
  controller closes a previously unobserved frame with a request still pending.
  Other browser contexts remain available. Normal close and lease termination
  use the same confirmed-disposal ordering; if confirmation fails, the
  deployed guardian's protection and the limits above apply.
- Cross-site frames run as part of their tab. Their HTTP(S) requests meet the
  same URL hook with that tab's ID. Frame initialization still occurs before
  releasing a frame that Chromium has paused. A cross-site frame's contents
  are not part of `read_page`, `find` or `get_page_text`; screenshots and
  coordinate input reach it.
- In documents whose scripts the driver can initialize before execution,
  `new Worker(...)` throws a `SecurityError`. This includes the tab's own
  document, ordinary cross-site URL frames, and same-process `about:blank`,
  `srcdoc`, `javascript:` and `document.write` frames. An already-running
  sandboxed frame may retain the original constructor and create workers;
  their intercepted HTTP(S) requests still meet the owning tab's URL hook.
  Shared workers, service workers, popups and other new top-level targets are
  unsupported and are closed; if one cannot be closed, the driver ends its
  session. Before releasing a popup, the driver takes its page offline,
  bypasses its HTTP cache and disables script execution, then closes it.
  Browser-level interception also refuses requests attributed to an unadopted
  popup. The opener continues normally. On Chromium older than 145, without
  per-page offline emulation, the opener also reports itself offline while
  a popup is being refused. A request the opener makes through a popup's
  first empty document uses the opener's connection and meets the hook as
  the opener's. Sites depending on these unsupported features may not work.
- `read_page` returns accessibility roles/names and element refs; `find`
  performs a case-insensitive substring search over that tree. Each read/find
  replaces that tab's refs. Navigation invalidates them. Ask for a new page
  read after a stale-ref error. Password values and page text are page data;
  choose which pages the model is allowed to see.
- Limits: ten tabs, 500 entries per page read, 24,000 characters per text result,
  16,000 characters per input/JavaScript action, a 30-second wait, a ten-second
  held key and at most 100 key repeats. Coordinates outside the viewport and
  invalid crop rectangles are refused. Dialogs are dismissed and reported.
  Paused requests and downloads are handled 256 at a time and the rest wait
  their turn; a tab's own page loads, its dialogs and its frames never wait
  behind them. A page that leaves more than 8,192 waiting, or 32 MiB of them,
  ends the session. Request ownership retains at most 8,192 frame/target
  identities per session, with at most 128 unresolved lookups and 128 targets
  in one ownership survey. Exceeding those bounds also ends the session.

The direct-Chromium abrupt-loss limitation has been reproduced in Linux
Chromium CI. To run the retained strict no-delivery characterization for
OPL-5952 against Chromium without a guardian:

```sh
MANDALA_TEST_CHROMIUM=/path/to/chromium MANDALA_TEST_STRICT_CDP_LOSS=1 \
  python -m pytest -q tests/test_browser_request_policy.py -k abrupt_cdp_loss
```

This opt-in assertion can fail when Chromium resumes the pending request;
passing on a particular build does not establish a transport-loss guarantee.
The default abrupt-loss test checks that the SDK ends, its context is eventually
removed, unrelated contexts work, and a late callback cannot send an SDK
continuation. Active-connection policy tests and successful close, expiry and
renewal-failure disposal tests always retain their strict no-delivery assertions.

A separate opt-in suite tests the real guardian with both sync and async
toolsets, for an abrupt SDK socket abort and an orderly WebSocket close:

```sh
MANDALA_TEST_CHROMIUM=/path/to/chromium \
  MANDALA_TEST_CDP_PROXY=/path/to/guardian-test-launcher.py \
  python -m pytest -q tests/test_browser_guardian.py
```

The launcher is supplied by the backend integration environment; the public
SDK does not bundle or download it. The test runs it with the current Python
interpreter and Chromium's root WebSocket URL as its argument. Its first stdout
line must be JSON containing `url`, a loopback WebSocket URL with the same
browser path; diagnostics go to stderr. It must proxy through the real
guardian and keep that guardian alive when the SDK disconnects. The test
terminates and waits for the launcher during cleanup.

When configured, these tests require the advertised guardian capability and
always assert no delivery of the held HTTP request, removal of the owned
context, continued operation of a foreign context, and no SDK continuation
from a late policy result. A direct observer enables no second interceptor.
They cut the SDK connection, not the guardian's connection to Chromium, and
do not replace the unprotected-loss characterization above. Without
`MANDALA_TEST_CDP_PROXY`, only this separate guardian suite is skipped.

**Explicit browser files.** `BrowserFilePolicy` binds one exact Computer client
(and its account authority), task ID, browser context and toolset. It cannot be
reused with another computer or toolset. The harness stages files before the
model can select them; model-supplied paths, URLs and unstaged Files API IDs
never trigger file reads or retrieval.

```python
from mandala_computer.anthropic import BrowserFilePolicy, MandalaBrowserToolset


def review_browser_action(context):
    print(context.member, context.tab_url, context.input)
    return input("Approve this action? [y/N] ").lower() == "y"


policy = BrowserFilePolicy(
    computer,
    task_id="task-123",
    guest_upload_roots=("/home/user/exports",),
    allowed_mime_types=("text/plain", "application/pdf"),
)
with MandalaBrowserToolset(
    computer,
    remote_file_policy=policy,
    configs={"file_upload": {"enabled": True}},
    confirm=review_browser_action,  # Your approval UI/callback; never omitted.
) as browser:
    staged = browser.stage_local_file(b"approved text", filename="notes.txt")
    # Alternatives, each called by trusted harness code:
    # staged = browser.stage_guest_file("/home/user/exports/report.pdf")
    # staged = browser.stage_document("file_123", authorized_bytes, filename="report.pdf")
    # Give staged.id to the model; file_upload uses document_ids=[staged.id].
```

The async toolset provides the same three staging methods with `await`.
`stage_local_file` takes caller-provided bytes, never a host filesystem path.
`stage_document` takes bytes already retrieved with your Files API authorization;
it performs no network fetch. `stage_guest_file` snapshots only regular,
single-link files beneath configured absolute guest roots. It rejects symlinks
in every path component, dot segments, FIFOs, devices and directories. Reads
are bounded and checked for concurrent mutation.

The inherited `confirm` gate remains mandatory when `file_upload` is enabled.
Its input identifies the exact sanitized filenames, byte lengths and SHA-256
hashes in the staged handles. The callback receives the current target URL,
and the driver retains the actual file input before asking. Approval cannot
be replayed against another context, call, input or changed document URL.
Dispatch consumes the selected handles and transfers immutable bytes in an
isolated JavaScript world. Refused approval leaves the staged handles available
for a later explicit request. Uploads into subframes are not supported.

Downloads are a separate opt-in: set `downloads=True` and `approve_download`
(Python) or `downloads: true` and `approveDownload` (TypeScript) on the policy.
The callback receives immutable filename, MIME type, size, SHA-256, computer,
task, context and source URL metadata, with no path. Return exactly `True`/`true`
within 30 seconds to publish a read-only guest path in `download_completed`.
Exceptions, timeout, cancellation and any other return value refuse publication.
Use that event path only while the toolset is alive; copy authorized bytes to
your durable storage before closing if needed. This driver never executes files.

Defaults and hard ceilings are 1 MiB per file, 4 MiB total staged uploads,
4 MiB total approved downloads, eight simultaneously staged uploads and eight
download attempts per context. Configure smaller limits if desired. Downloads
from untracked frames (including beyond the 256-frame tracking limit) are canceled. Supported
MIME types are plain text (`.txt`, the default), CSV, JSON, PDF, PNG and JPEG.
Extension and content screening is limited to UTF-8/JSON validation or file
signatures; it is not malware scanning. Suspicious filenames are reduced to
an ASCII basename, while actual download storage uses Chromium GUIDs.

Guest operations require Linux with Python 3.8+ and the Computer API's root
execution authority. Downloads also require tmpfs mounting and a non-root
desktop identity. They fail closed when those facilities are unavailable.
Each context gets a private root-owned quarantine with `noexec`, `nodev`,
`nosuid`, a 128-inode ceiling and a byte ceiling of twice the configured total
plus 64 KiB (including the protected copy). Per-file limits govern acceptance;
a response can temporarily fill this bounded quarantine before cancellation.
Completed downloads are copied into new protected inodes before approval, so
an old writable browser descriptor cannot alter the approved copy.

Close, socket loss, lease expiry and revocation stop publication and attempt
cleanup. A detached guest guardian removes the quarantine after five minutes
without a heartbeat, or two hours absolute, checked every five seconds. These
are guest monotonic running-time bounds, not a promise about time spent powered
off. Unmounting leaves an inaccessible backing directory; open descriptors can
retain only the bounded detached mount. If remote execution or cleanup cannot
be confirmed, close reports an error and `file_cleanup_failed`/`fileCleanupFailed`
in session status stays true; retry close. An exec timeout does not prove the
guest command stopped, and a late-created quarantine still has its guardian.

This policy controls this SDK's file channel. It is not isolation from guest
root, another account-authorized shell tool, or another browser-control holder.
Approval gives the selected page access to the uploaded bytes; it cannot control
what that page does with them afterward. Apply account permissions and network
policy separately.

**Renewable sessions.** Explicitly opt in to a 30-minute active lease, renewed
on the same socket up to a two-hour absolute limit from creation. A server too
old for this mode rejects it; it never silently falls back to a ten-minute
session.

```python
from mandala_computer import BrowserSessionPolicy

with MandalaBrowserToolset(
    computer,
    url_policy=allow_example,
    session_policy=BrowserSessionPolicy(lease_seconds=1800, max_duration_seconds=7200),
) as browser:
    # Run the toolset normally. Renewal continues during actions/confirmation pauses.
    print(browser.session_status)  # starts as not_started; refreshed on each read
```

Lease and maximum are integer seconds with `60 <= lease <= maximum <= 7200`.
The attachment credential expires after the shorter of ten minutes and the
initial lease, can attach once, and cannot renew itself. `expires_at` (TypeScript:
`expiresAt`) denotes only that attachment deadline in this explicitly versioned
mode. The active and absolute deadlines are separate. There is no separate idle
timeout; a connected browser prevents automatic idle suspension and continues
to consume computer resources. Disconnect, revocation, computer lifecycle changes,
failed renewal or the absolute cap end the session; no action is replayed and no
context is silently replaced. Renewal uses fresh account/member authorization,
so revoked keys and lost membership fail on the next renewal. Keep that credential
valid and always close the toolset.

`session_status` reports `state`, `remaining_seconds`, `lease_expires_at`,
`absolute_expires_at`, and a redacted `terminal_error`. Set `auto_renew=False`
on the policy to stop at the initial lease.
Remaining time is advisory and conservative, based on server time and monotonic
elapsed time; client wall-clock skew does not lengthen a lease. A renewal that
fails in passing (a lost connection, a timeout, a 408, 429 or 5xx) is retried
with backoff, honouring `Retry-After`, until shortly before the lease deadline.
Any other refusal, including every 409 whatever its `reason`, or running out of
time ends the session and closes the socket at once. Status reads are local and
do not call the API.

`create_browser_connection(session_policy=BrowserSessionPolicy())` opts a raw
CDP client in; call `renew_browser_connection(connection.id)` before each lease
expires. Both methods also exist on the async computer. Raw connections do not
auto-renew.

For other CDP integrations, the computer also exposes connection lifecycle
methods. The returned token is a browser-control secret: keep it outside model
context and send it only in an `Authorization: Bearer` header. Never use the
account API key as a WebSocket credential.

```python
connection = computer.create_browser_connection()
try:
    # Connect your CDP client to connection.url with the header:
    # Authorization: Bearer <connection.token>
    print(connection.expires_at)  # expires even while connected
finally:
    computer.revoke_browser_connection(connection.id)
```

The async computer offers the same methods with `await`. Tokens are omitted
from `repr(connection)`, but the `token` attribute still contains the secret.


### OpenAI Agents SDK sandbox

The [OpenAI Agents SDK](https://openai.github.io/openai-agents-python/) runs a
`SandboxAgent`'s shell, file and patch tools inside a sandbox that a sandbox
client provides. `mandala_computer.openai_agents` is that client for Mandala:
each sandbox session is one computer, created when the run needs it and
released when the run ends. The agent definition stays the same as with the
SDK's local or Docker clients; only the run config changes.

```sh
pip install 'mandala-computer[openai-agents]'   # openai-agents 0.24
```

```python
import asyncio

from agents import Runner
from agents.run import RunConfig
from agents.sandbox import SandboxAgent, SandboxRunConfig
from agents.sandbox.capabilities import Shell

from mandala_computer.openai_agents import (
    MandalaSandboxClient,
    MandalaSandboxClientOptions,
)

agent = SandboxAgent(
    name="builder",
    instructions="Work in the workspace. Run what you write.",
    capabilities=[Shell()],
)


async def main() -> None:
    # The Mandala key comes from MANDALA_API_KEY or a saved profile, as for
    # AsyncClient(); the model key is the Agents SDK's own (OPENAI_API_KEY).
    async with MandalaSandboxClient() as client:
        result = await Runner.run(
            agent,
            "Write a Python script that prints the first ten primes, and run it.",
            run_config=RunConfig(
                sandbox=SandboxRunConfig(
                    client=client,
                    options=MandalaSandboxClientOptions(size="small"),
                ),
            ),
        )
        print(result.final_output)


asyncio.run(main())
```

`MandalaSandboxClient(client)` takes an `AsyncClient` you already have, which
then stays yours to close; without one it makes its own and closes it on
`aclose()` or at the end of the `async with`. Closing the client also shuts
down any session that was never closed, as its `on_shutdown` says, and a
session whose start is cancelled midway is cleaned up like one whose start
failed. The key stays on the client.
The options and the saved session state never carry it, so a run state saved
for later can be resumed by another process that holds its own key.

A session returned by `client.create()` or `client.resume()` can be passed
directly as `SandboxRunConfig(session=session)`. The runner prepares its
workspace before the first tool call, including manifest files and any needed
snapshot restore. The caller owns that session: call `await session.aclose()`
after the run to save its workspace and apply its shutdown policy.
Before adding capabilities such as `Skills` to a resumed, snapshot-restored, or
idle-suspended session, call `await session.start()` and then pass the session
to the runner. This prepares the kept or restored workspace before the SDK
applies the new entries. If the session is not ready and running and startup
would keep or restore workspace contents, capability manifest changes raise a
`ConfigurationError` before changing the manifest. A fresh workspace without a
restorable snapshot can accept those capabilities directly.

`MandalaSandboxClientOptions` decides what computer a session gets. Every field
is optional, and `options` may be left out of `SandboxRunConfig` altogether:

| Option | Default | |
| --- | --- | --- |
| `size` | the template's | a catalogue shape from `client.sizes.list()`; the likeliest to start in about a second. Not with the next four |
| `template`, `cpu`, `ram_mb`, `disk_gb` | the template's | the same as for `computers.create()` |
| `name` | `agents-<session>` | the computer's name; without one it is named after the session, so a computer left behind can be traced |
| `workspace_id` | none | the same as for `computers.create()` |
| `ends_in_hours` | `24` | a safety end time: the platform stops the computer then, keeping its disk, even if the process that made it is gone. Sent with the create, so even a computer left behind stops on its own; an answer without it fails the session, and an unnamed session's computer is found by name and deleted. `None` for none |
| `on_shutdown` | `"delete"` | what happens to the computer when the session ends: `"delete"`, `"stop"` or `"suspend"`. The delete waits for a confirmed save (see below); use `"stop"` for a run you mean to resume |
| `exposed_ports` | none | ports the SDK may expose, served through [public URLs](#public-urls) |
| `public_url_access` | the plan's | `"public"` or `"private"` for those URLs |
| `launch_timeout_s` | `300` | how long creating (or restarting) a computer may take to answer |

Unknown fields are refused, as are a `size` combined with explicit numbers, a
port outside 1 to 65535 or 22, and an end time that is not more than 0 and at
most 8784 hours.

#### Exposed ports

A port the agent's tools serve becomes reachable through a public URL. Name it
in `exposed_ports`, then resolve it from the session; the first resolve makes
the URL (or reuses one the computer already has for that port, changing its
access to `public_url_access` when that is set and differs), and the endpoint
is HTTPS on 443:

```python
from agents.sandbox import Manifest

options = MandalaSandboxClientOptions(exposed_ports=(8000,))
session = await client.create(manifest=Manifest(), options=options)
async with session:
    await session.exec("nohup python3 -m http.server 8000 >/dev/null 2>&1 &")
    endpoint = await session.resolve_exposed_port(8000)
    print(endpoint.url_for("http"))  # https://<label>.<base_domain>/
await client.delete(session)
```

The server must listen on `0.0.0.0`, not `127.0.0.1`. A private URL needs an
account API key without an expiry (`Authorization: Bearer`; an expiring key or
guest token gets 401) or a signed-in browser to open. A
port that was not in `exposed_ports` is refused by the SDK; a plan without
public URLs, or one at its limit, raises `ExposedPortUnavailableError` with the
platform's `code` in its `context`. URLs the session made are removed when it
shuts down, along with one still being made when shutdown begins; ones that
already existed are left alone. A session that is shutting down refuses new
ports. Each URL the session asks for carries a label of its own
(`agents-<session>-<port>-<random>`), which is how one whose answer was lost
is told apart from anyone else's on the same port.

#### Shutdown, and resuming

When the runner owns the session it persists the workspace snapshot (if the
run config has one), shuts the session down, and calls the client's
`delete()`. Shutting down applies `on_shutdown` once. The default is
`"delete"`, as with the SDK's other backends: with a snapshot store (the
runner gives every session one unless told otherwise) the computer is
deleted only after the last confirmed save, and stopped instead when there
is none. Files written after that save by background processes you started
are lost with the computer. Use `on_shutdown="stop"` when you intend to
resume.

- `"delete"` destroys the computer and its disk. A later resume of the saved
  run state makes a new computer from the same options and restores the
  workspace from the snapshot.
- `"stop"` keeps the disk. A resume starts the same computer again (and sets
  its end time again), and the workspace is still on it.
- `"suspend"` keeps the disk and the RAM, so a resume picks up running
  processes as they were. A computer that cannot be suspended at that moment
  is stopped instead.

**The disk wins.** While a computer exists, its disk is the truth about the
workspace, and a snapshot is used only to rebuild a computer that is gone. A
resume onto the same computer, or a second start of a session after a failed
health check, never restores a snapshot over the disk, however old the
snapshot, and applies only the manifest's ephemeral entries again, so files
the agent edited stay edited. A rebuilt computer is restored from the snapshot; if that restore
fails, the new computer, which holds nothing yet, is deleted and the error
raised, and the snapshot is untouched. A computer whose first start never
finished (its restore failed and it could not be deleted) is not trusted:
the saved state says so (`initialized`), and a resume onto it restores again.
A check of whether the computer is
running that cannot reach the platform raises rather than answering "not
running".

A kept computer keeps its disk on your plan until it is deleted. A resume
reattaches a running computer as it is, starts a stopped or suspended one, and
replaces one that is gone or can never run again. A computer the resume
started is stopped again if the rest of the resume fails or is cancelled. One
it cannot read at all (a
key without access, the platform unreachable) is an error rather than a reason
to make another. A save that fails while the session is closing still shuts it down (a stop,
the save being unconfirmed) before its error is raised. A failure to stop or
delete at shutdown is logged on the
`mandala_computer.openai_agents` logger with the computer's id rather than
raised over the run's own outcome; the end time is the backstop for that.

A computer may also be suspended after its host's idle window (30 minutes by
default, and it can be off). The next command or file transfer resumes it, which
takes about a second.

#### How it behaves, and what it refuses

- **Commands run as `root`, with no display**, in the workspace root
  (`Manifest.root`, `/workspace` unless you set another), with the manifest's
  environment. They are started in the background and their output is read
  at offsets the client keeps, so a command may run longer than one HTTP
  request, a read that fails transiently is asked again without losing
  output, and a timeout or a cancellation (including one while the command is
  still being started) stops the command rather than leaving it running. Each
  command costs a start and at least two reads. On a platform without
  execution ids the older consuming poll is used, and any failed read fails
  the command rather than risking silently dropped output.
- **Files** go through the computer's file API, a request at a time up to 64
  MiB and in chunks past that. Paths are resolved inside the computer before
  every read and write, so a symlink that points out of the workspace is
  refused.
- **Workspace snapshots** are a tar of the workspace root, staged under `/tmp`
  in the computer and moved through the file API, so any snapshot store the SDK
  offers works. A snapshot is saved only in a form a restore accepts: a hard
  link is saved as a file with the same bytes, and a symlink with an absolute
  target inside the workspace as the equivalent relative one. A symlink that
  points outside the workspace (a virtualenv's link to the system Python, say)
  cannot be restored, so persisting fails, naming it. An absolute target
  with a `..` in it is refused the same way rather than guessed at. With a
  snapshot store configured, `on_shutdown="delete"` deletes the computer only
  when the store has confirmed a save covering everything the session did;
  if that save failed, was cancelled, never ran, or a command or write came
  after it or was still under way when it captured the workspace, the
  computer is stopped instead, keeping its disk. The same goes for a session
  where a command's start or a file write was sent but its answer lost, or a
  command that had to be stopped could not be confirmed stopped: it may still
  run or land unseen, so the session's saves are no longer trusted as
  complete. That is kept in the saved state (`uncertain`) and survives a
  resume onto the same computer; only a new computer clears it. A workspace archive larger than a restore can upload (2 GiB) is
  refused rather than saved.
  Saves in one session run one at a time. A session that never
  finished starting (a restore that failed, say) never saves over the
  snapshot and never deletes its computer.
- **Refused, before anything is created**: manifest users and groups, mount
  entries, and path grants with a `host_path`. Refused when asked for: a
  `user` other than `root` on a command or file call, and PTY sessions (the
  shell tool then runs each command once, without an interactive session).
  Nothing ever falls back to running on the machine your code runs on.
- **Errors are the SDK's own**: a failed create or resume is a
  `WorkspaceStartError`, a command that could not be run or read an
  `ExecTransportError`, a timeout an `ExecTimeoutError`, a missing file a
  `WorkspaceReadNotFoundError`. Each keeps the platform's status and `code` in
  `context` and sets `retryable` from
  [`is_transient()`](#errors); the platform's own error is
  the `cause`.
- **The supported Agents SDK line is 0.24.** The client implements that SDK's
  provider hooks, some of them underscored, so the extra pins
  `openai-agents>=0.24.0,<0.25.0` until a newer line has been tested.

### Events

A computer never tells you anything unless you ask, and the only general way to
ask is `screenshot()` — which is the most expensive call on the API, paid per
iteration, forever, to learn that nothing has changed. `events()` is the other
direction: a socket the platform pushes down, so a loop can wait for something
to happen instead of paying to find out that nothing has.

```python
for ev in c.events():
    if ev.type == "process.exited" and ev.pid == job.pid:
        print("finished", ev.exit_code)
        break
```

Most of the time you want one event, not a loop, and `wait_for()` is that:

```python
c = client.computers.create(template="base")
c.wait_for("computer.ready")  # in place of screenshotting until it looks up
```

`process.exited` covers every command on the computer. To wait for a particular
job and collect its output, use the [background-command polling loop](#long-running-commands)
until `status.drained` is true. An event-based wait must match the job's PID and
use a cursor established before starting the job, so a fast exit is not missed.

Both close the socket on the way out. `wait_for()` always does; a `for` loop
does it through the generator's own cleanup, which CPython runs promptly — use
`contextlib.closing` if you need the guarantee rather than the habit.

**What arrives.** Every event carries `type`, `at`, `computer`, `seq`, `cursor`,
`source`, and the payload both verbatim in `data` and promoted onto the fields
the type actually uses:

| `type` | what it carries |
| --- | --- |
| `window.opened`, `window.focused` | `window`, the same record `windows()` returns |
| `window.closed`, `window.blurred` | `window_id`, and nothing else |
| `process.exited` | `pid` and `exit_code` — or `lost`, when the guest stopped knowing about the command |
| `clipboard.changed` | `selection`, either `clipboard` or `primary`. Not the contents |
| `file.changed` | `watch`, and then `path`/`kind`/`is_dir` — or `armed`, or `lost_reason`. See below |
| `computer.ready` | the desktop session is up and accepting input |
| `computer.idle` | `idle_seconds`. Holding this socket open is not activity |
| `computer.started`, `.stopped`, `.suspended` | `status`, and `previous` where there was one |

Ignore a `type` you do not recognise. The vocabulary grows, and one this SDK
predates still arrives whole, with its payload in `data`.

**It reconnects, and it keeps your place.** The position after the last event you
actually *consumed* is what a reconnect resumes from, so a socket that drops
mid-loop does not lose the `process.exited` you were waiting for. Where the host
can no longer replay that far you get a `gap` event rather than silence — not an
error and not swallowed, because it is the signal to reconcile against
`windows()` or `job.poll()` rather than to assume nothing happened. Read
`stream.cursor` if you want to keep your own place across a process restart, and
pass it back as `since=`.

Three frames are about the *stream* rather than the computer, and reach you as
events because a client cannot ignore what it was never handed: `gap`, `closed`
(the host ending the socket deliberately) and `capabilities` (the vocabulary
being revised under an open one).

**`computer.ready` has a trap in it, and this SDK takes it out.** It fires once
per desktop *session*, so a machine that has been up for an hour will never send
it again — waiting for it over a raw socket waits forever. The opening frame
carries the state instead, and a stream joining an already-ready desktop yields a
`computer.ready` marked `synthesized` as its first event. So the `wait_for` above
returns at once on a computer somebody else already started.

**Watching a directory.** `file.changed` is the one type that never arrives
unasked. Nominate a tree — one path, or up to four — when you open the stream,
and you are sent changes under it and nothing else:

```python
from contextlib import closing

with closing(c.events(watch="/home/user/out")) as stream:
    for ev in stream:
        if ev.type == "file.changed" and ev.path:
            print(ev.kind, ev.path)  # created / modified / deleted
```

It is an option on the *connection*, not a filter you apply afterwards: without
a nomination no `file.changed` can reach that socket at all, and `wait_for()`
refuses rather than waiting out its timeout if you ask for one without a
`watch=`. The tree is watched all the way down; nothing is announced about what
is already in it, and a rename inside it is a `deleted` and a `created` rather
than a move.

```python
ev = c.wait_for("file.changed", watch="/home/user/out", timeout=120)
print(ev.kind, ev.path)
```

That wait ends on a *change* and on nothing else. Two of the three shapes below
share the `file.changed` name without naming a file, so a wait matched on the
type alone would return the arming marker on a fresh nomination and a real
change on a tree somebody else had already armed — the same call meaning two
different things depending on who got there first. The markers still arrive on
`events()`, and `stream.watching` folds them into each tree's state. If the wait
times out and a nominated tree never armed, the error says so.

**Match on what `hello` gives back, not on what you sent.** The host normalises
a nomination — a trailing slash and a `.` segment are cleaned away — and the
cleaned form is what every event carries in `ev.watch`. The cleaned nomination
is where the answer is, and it carries the half a client gets wrong — through
`on_connect`, which is handed the state as the connection opens, or from
`stream.watching` once it has:

```python
from contextlib import closing
from mandala_computer import Hello


def show_watches(hello: Hello) -> None:
    for tree in hello.watching or []:
        print(tree.path, tree.armed)


with closing(c.events(watch=["/home/user/out/", "/srv/build"], on_connect=show_watches)) as stream:
    for ev in stream:
        if ev.type == "file.changed" and ev.path:
            print(ev.watch, ev.kind, ev.path)
```

Iteration opens the connection and calls `show_watches` with the initial,
normalised watch state before yielding events. The loop then receives every
event, including the first; interrupt it when finished, and `closing` releases
the connection. The callback runs again if the stream reconnects. `on_connect`
rather than reading `stream.watching` before the loop, because nothing has
connected yet at that point: read from the stream first and `watching` is
`None`, which is not the same statement as "nothing armed".

`armed` is whether the tree is *already being watched*. A watch is not live the
moment the nomination is accepted — the guest has to be asked, and on a computer
nobody has opened a terminal on the host installs the watcher first — and inotify
reports changes rather than state, so anything that happens before a watch arms
is never reported. Until a tree is armed, silence means "not watching yet"
rather than "nothing has changed".

So `armed: false` means wait for that tree's `file.changed` with `ev.armed` set.
`armed: true` means live *now*, and no event is coming to say so — somebody else
nominated it first and the guest answers a nomination once. Same split as
`ready`: state in the opening frame, transitions on the stream. `stream.watching`
tracks both, so read it rather than only listening.

Two of the three payload shapes carry no `path` at all, and they are not
decoded into an event with an empty one:

| shape | what it means |
| --- | --- |
| `watch`, `path`, `kind`, `is_dir` | something under the tree changed |
| `watch`, `armed` | the tree is live from here on. Arrives again after anything that re-arms it |
| `watch`, `lost_reason` | the picture of this tree is wrong |

`lost_reason` is `"flood"` (transient — re-read the tree and keep listening),
`"budget"` (the tree does not fit the watch; nominate a narrower path) or
`"unwatchable"` (not there yet, not a directory, unreadable, or a symlink, which
is refused rather than followed). Only `unwatchable` means the tree is not being
watched, and it recovers on its own — nominating the directory a job is about to
create is a supported thing to do, and the recovery is announced by `armed` and
by nothing else.

That difference moves `stream.watching`: an `unwatchable` takes the tree back out
of the armed set and the other two leave it in, because under those the tree *is*
being watched and merely reported incompletely. So the list keeps answering the
question `armed` is for — whether silence about this tree means anything — rather
than the question of whether anything has gone wrong.

**`source` is worth reading.** `daemon` means the platform observed it. `guest`
means the machine reported it about itself — every `window.*`,
`clipboard.changed`, `file.changed` and `computer.ready` — and anyone with root
inside that guest can make those say anything. They are your machine describing
itself, which is exactly as much as they are worth. A window title is content;
treat it like one.

**What a given computer can emit** is on the opening frame, not fixed by the
platform: a guest with nowhere to run a watcher produces no `window.*` and no
`computer.ready`.

That half does not go missing all at once, which is the part worth knowing. The
desktop watcher needs the guest's terminal channel *and* the X bindings; the file
watcher needs the channel alone, because it is written against libc's own inotify
calls. So every Linux image the platform has published can emit `file.changed`,
including the ones that predate the bindings and emit no window events at all — a
computer whose vocabulary names `file.changed` and no `window.*` is ordinary, not
broken. `GUEST_EVENT_TYPES` is the provenance question (what `source` says);
`DESKTOP_EVENT_TYPES` and `CHANNEL_EVENT_TYPES` are the availability one.

```python
from contextlib import closing

with closing(c.events()) as stream:
    for ev in stream:
        print(stream.event_types)  # what this computer says it can emit
        print(stream.windows)  # the desktop this connection joined, or None
        break
```

Both `stream.event_types` and `Hello.events` — the same list, read off an
`on_connect` hook — are `None` where the opening frame named no vocabulary at
all, which is a different answer from the empty list and is kept apart from it
on purpose: empty means this computer emits nothing, and `wait_for()` refuses
against that. Test for `is None` before iterating.

`wait_for()` reads the same list and refuses rather than waiting out its timeout
when *none* of the types you asked for can arrive — on a Windows guest, or an
image built without the X bindings the watcher needs. It refuses a suspended or
stopped computer for the same reason: this is the one part of the API that does
**not** resume a suspended computer for you.

```python
c.wait_for("window.opened", timeout=30)
# MandalaError: vm-1 cannot emit window.opened, so waiting for it would never end.
```

A nomination is refused before any of that: a path this host cannot honour is a
`400` on the upgrade, and a computer already watching all 32 trees it can watch
at once across every stream open on it is a `409`. Neither is retried: they are
decisions rather than weather.

A computer holds at most 8 event streams at once, and an account 128 across its
computers that share a server. Each `events()` iteration or `wait_for()` call
holds one while it runs. A stream past either limit is refused with a `409`,
which raises `MandalaError` naming the limit and is not retried, including when
it happens on a reconnect. No open stream is closed to make room, so it works
again only once another one closes. To wait for many things on one computer,
pass several types to one `wait_for()` or read one `events()` stream.

`events_url` is absent on Windows and macOS computers and on a watch-only
connect surface, and the credential in it is rotated by a restart — which is why every reconnect
re-reads the computer rather than reusing a URL that is now a 401 nobody can
explain.

The async half is the same object awaited:

```python
async for ev in c.events():
    ...

await c.wait_for("computer.ready")
```

### Webhooks

The other transport for events. The stream is for a caller that is attached and
waiting; a webhook is for one that wants to be *woken* — CI, a queue worker,
anything that would otherwise poll. A subscription makes the platform POST this
account's events, signed, to an `https://` endpoint you chose:

```python
hook = client.webhooks.create(
    "https://ci.example.com/mandala",
    events=["process.exited", "computer.ready"],  # omit for every type
    computers=["vm-3f9a1c2b7d4e"],  # omit for every computer; need not exist yet
)
print(hook.secret)  # whsec_… — shown ONCE. Store it now.
```

macOS computers send no webhook events at all: a subscription that names one is
accepted and receives nothing for it, so poll the computer instead. Windows
computers never send `window.*`, `clipboard.changed`, `computer.ready` or
`process.exited`; they do send the other `computer.*` types. Events reported from
inside the computer (`source` `"guest"`) reach webhooks at a limited rate per
computer, and one whose `data` is over 16 KiB is not sent; both still reach the
stream.

The secret is not readable again. `client.webhooks.rotate(hook.id)` mints
another and answers it the same way, and the old one goes on being honoured for
24 hours, during which every delivery carries two signatures.

What arrives at the endpoint is the event object exactly as the stream frames it
— `type`, `at`, `computer`, `seq`, `cursor`, `source`, `data` — byte for byte,
with nothing wrapped around it. `data` is left out of an event that has none, and
a test delivery (`type` `webhook.test`) has neither `seq` nor `cursor`. `cursor`
is the bridge back to the stream: a job woken by `process.exited` that wants
everything since can open `c.events(since=event["cursor"])`. The request carries
the three [Standard Webhooks](https://www.standardwebhooks.com) headers, and
`verify` is what a receiver calls on them:

```python
import json

from mandala_computer import verify

secret = hook.secret  # from wherever you stored it


# In a request handler. `raw` is the body EXACTLY as it arrived, as bytes —
# never `json.dumps(request.json)`; the signature covers the bytes on the wire.
def handle(headers: dict[str, str], raw: bytes) -> int:
    if not verify(secret, headers, raw):
        return 401
    event = json.loads(raw)
    ...  # atomically persist the delivery id and enqueue new work durably
    return 200
```

`verify` checks the signature against the raw bytes and refuses a
`webhook-timestamp` more than 300 seconds from your clock. This checks freshness,
not whether you already handled the delivery. A captured attempt can remain
valid for up to twice the tolerance after its earliest acceptance, because the
check accepts timestamps on either side of your clock. Retries also carry the
same `webhook-id` with a fresh timestamp and signature.

Keep delivery ids in durable storage for the full redelivery horizon your
receiver supports, with a margin, and cover that captured-attempt validity
window too. Atomically record the id with the durable enqueue or business
operation so concurrent requests and crashes cannot admit duplicate work.
Acknowledge an already recorded delivery without enqueueing it again. A
retention period alone does not guarantee exactly-once processing; downstream
work must also handle retries idempotently. A secret of the wrong shape, or a
body handed over as text, is a `ValueError` rather than a quiet `False` — neither
is something a forged request can cause.

Acknowledge with a 2xx after that durable acceptance, before doing slow work.
An attempt is cut at ten seconds and counted as a failure; anything else is
retried, eight attempts over about fourteen hours, and then the delivery is
`exhausted` — visible, never
silently dropped:

```python
for d in client.webhooks.deliveries(hook.id):  # newest hundred, newest first
    if d.is_finished and not d.is_delivered:
        print(d.id, d.event_type, d.state, d.attempts, d.last_error or d.last_status)

# A delivery exhausts about fourteen hours after it was queued, so on a busy
# subscription it is far from the newest: filter, or page back with `before`.
exhausted = client.webhooks.deliveries(hook.id, state="exhausted", limit=50)
older = client.webhooks.deliveries(hook.id, before=exhausted[-1].id) if exhausted else []
```

`limit` is 1 to 100 and `state` one of `pending`, `in_flight`, `delivered`,
`exhausted` or `dropped`; either outside that is a `ValueError` before anything
is sent. A page shorter than `limit` is the last one.

Finished deliveries are kept until seven days after they were queued, and at
most the newest 200 in each finished state (`delivered`, `exhausted`,
`dropped`) per subscription, so on a busy subscription one can be gone within
minutes; a `before` id pruned that way is a 400, and the page to ask for then is
the newest. Events dropped while the subscription's queue is full (10,000
unfinished deliveries) are one `dropped` delivery per stretch, for the first of
them, whose `last_error` is `queue full` or `queue full: N events dropped`:
match on the `queue full` prefix and read the count from it, rather than
counting rows. A `test()` sent to a full queue comes back already `dropped` and
is never sent.

The subscription itself
says why its newest attempt failed: `hook.last_error` is a `WebhookLastError`
(`at`, `status`, `error` and the `delivery` it was for), or `None` once an
attempt is accepted. `hook.created_by` names who created it or last changed its
URL: a person's email, or `apikey:` and a key id.

`last_error` is a line for a person — `timeout`, `dns`, `refused`, `reset`,
`tls`, `status 503` and others the platform may add — not a vocabulary to
switch on. Branch on `state`, `last_status` and `attempts`.

An endpoint that keeps failing is switched off: once a delivery runs out of
attempts and nothing has been accepted for a day, the subscription reads
`enabled=False` with `disabled_reason="failing"` — `hook.is_failing` — and
pending deliveries are dropped. `client.webhooks.update(hook.id, enabled=True)`
starts it fresh. When the account moves to a plan without webhooks, its
subscriptions read `disabled_reason="plan"` and `enabled=True` is refused (402);
choosing a plan with webhooks enables them again, oldest first, as many as the
plan allows. A subscription reads `disabled_reason="creator_removed"` when the
person in `created_by`, or the person who last turned it back on, was removed
from the account, left it, or was made a viewer, `"key_revoked"` when the key it
was made, retargeted or last turned back on through was revoked as leaked from
the dashboard, and `"session_revoked"` when the dashboard session it was made,
retargeted or turned back on from was signed out as leaked; none of these three
comes back on its own, and an owner or member enables it again with an update.
No field names who last turned it back on, so `created_by` can be someone still
in good standing. An update sends only what you name; `events=[]` or
`computers=[]` clears that filter back to everything, and naming nothing is
refused rather than sent. `client.webhooks.test(hook.id)` queues one signed
delivery of a synthetic `webhook.test` event through the ordinary path, and the
outcome is read from `deliveries`.

While the account is suspended nothing new is queued and nothing is sent.
Events during a suspension are skipped for good, and no `gap` stands in for
them, so reconcile with a listing and each computer's `events_url` after
reactivation. Deliveries already pending go out after reactivation with their
original body, so `at` can be old. Reads still answer; every write,
`webhooks.test` included, is a `PermissionDeniedError` with `reason` `revoked`.

A `gap` delivery has no `seq`, and arrives whatever `events` filters on: the
host holding that computer was out of reach for longer than its event journal
holds, so events were lost. Reconcile with a listing rather than assume nothing
happened.

Ten subscriptions per account on a plan that includes webhooks, none on a trial; the
eleventh is a `ConflictError` naming the cap. The endpoint must resolve to a
public address — a private, loopback or link-local one is a 400 at create.

### Public URLs

A public URL serves a port inside a computer at `https://<label>.<base_domain>`,
on port 443 with no port in the address. `base_domain` is in the listing
(`client.public_urls.list(computer_id).base_domain`, such as `mandala.dev`), and every `PublicUrl`
carries its whole `url` and `hostname`, so nothing needs to build the address.
The app must listen on `0.0.0.0:<port>`, not `127.0.0.1`.

```python
computer_id = "vm-..."
served = client.public_urls.create(computer_id, 3000)  # a label is picked
print(served.url)  # https://brave-otter-3f2a.<base_domain>
client.public_urls.create(computer_id, 8000, label="my-demo", access="private")
client.public_urls.update(computer_id, served.id, port=8080)  # or access="private"
listing = client.public_urls.list(computer_id)
# listing: .enabled, .reason, .limit, .base_domain, .public_urls
client.public_urls.delete(computer_id, served.id)
```

These ID-based calls do not fetch the computer or need its host to answer.
List and delete also work for computers marked `lost`, so their URLs can be
removed after a host is written off. Create and update accept an `unreachable`
computer, but cannot make its application reachable until its host recovers.
With `AsyncClient`, use the same calls with `await`.

Existing handles still support `c.public_urls()`, `c.create_public_url(...)`,
`c.update_public_url(...)` and `c.delete_public_url(...)`. If all you need is URL
management, prefer `client.public_urls` over fetching a handle with
`client.computers.get(...)`, which needs the computer's host.

`access` is `"public"` (anyone with the link) or `"private"`. Omitted access
defaults to public on paid plans and private on trials; trials cannot request
public access. A private URL accepts an account API key that does not expire,
sent as `Authorization: Bearer` (a workspace-scoped key only on that
workspace's computers, a key limited to computers only on those; never a key
with an expiry or a guest token, which get 401), or a browser signed in to that
URL through the dashboard's Open button. Creating or changing a URL with a key
that expires raises `PermissionDeniedError` (403). The API key
never reaches the app. The label is the URL and never
changes; delete the URL and make another for a new name. A deleted URL's label
stays with the account: no other account can ever take it, and the account may
use it again unless the platform has blocked it. A port outside 1 to 65535,
port 22, an empty label or another `access` is a `ValueError` before any
request. The listing comes back whether or not the URLs can answer:
`enabled=False`, with a `reason`, where public URLs are off, the plan includes
none, or the computer runs macOS, which does not support them. How many a
computer may have is `limit`. The async client has the same methods.

A URL serves a running computer. While the computer is stopped or suspended it
answers `503`, and traffic never starts or resumes it; a port nothing listens on
is a `503` too. The app has 100 seconds to start answering, and any request still
open after five minutes is ended, WebSockets and event streams included, so
clients must reconnect. For an account created in the last 14 days, a browser
sees a warning page first; an agent driving a browser skips it by sending the
request header `mandala-skip-warning` with any value. The API reference lists the
size, concurrency and rate limits.

The platform's refusals keep its `code` on `APIError.code`:

| Code | Status, class | What it means |
|---|---|---|
| `LABEL_TAKEN` | 409 `ConflictError` | the label is taken: by another URL, by the platform's block, or because another account has ever held it. Choose another |
| `PUBLIC_URL_LIMIT` | 409 `ConflictError` | the computer has as many as its plan allows (`limit`) |
| `WORKSPACE_MOVING` | 409 `ConflictError` | the computer's workspace change is unsettled. With `reason: "contention"` it clears once the move finishes; with `reason: "unsupported"` check the change in the dashboard |
| `UNSUPPORTED_ON_MACOS` | 409 `ConflictError` | creating or changing a URL on a macOS computer, which does not support them. Final; listing and deleting still work |
| `INVALID_LABEL`, `INVALID_PORT`, `INVALID_ACCESS` | 400 `APIError` | the label is reserved or reads as the platform's or another company's address, or a value the SDK did not catch first |
| `PLAN_REQUIRED` | 402 `PlanLimitError` | the account's plan includes no public URLs |
| `PUBLIC_ACCESS_REQUIRES_PLAN` | 402 `PlanLimitError` | trials support private URLs only; use private access or choose a paid plan |
| `PUBLIC_URLS_BLOCKED` | 403 `PermissionDeniedError` | the platform has turned public URLs off for this computer or account |
| `PUBLIC_URLS_DISABLED` | 404 `NotFoundError` | public URLs are not enabled on this platform. It reads like "computer not found", so check the `code` |
| `RATE_LIMITED` | 429 `RateLimitError` | too many made by this account in the last 24 hours, deleted ones included; `retry_after` says when to try again |

`is_transient()` answers `False` for `LABEL_TAKEN`, `PUBLIC_URL_LIMIT`,
`UNSUPPORTED_ON_MACOS`, `PUBLIC_URLS_BLOCKED` and `PUBLIC_URLS_DISABLED`, and for
a `WORKSPACE_MOVING` that says `unsupported`; `True` for `RATE_LIMITED` and a
`WORKSPACE_MOVING` move in progress.

### Credential gateway

A credential gateway binding lets code inside a computer call one HTTPS API
with a secret the computer never holds. The computer sends its request to the
binding's `base_url`, followed by the provider's path, with the placeholder as
its API key (`Authorization: Bearer <placeholder>` or `x-api-key:
<placeholder>`); the platform swaps the placeholder for the secret's latest
value on the way out, over verified TLS to exactly `origin` on port 443, for
the allowed `methods` on paths under `path_prefix` only. The secret goes
upstream as `Authorization: Bearer <secret>`, or as `x-api-key: <secret>` with
`auth_header="x-api-key"`. Nothing is delivered into the computer, so nothing
in it can read the secret.

The secret's value must be printable ASCII with no spaces or line breaks, except
that one line break at the very end (`\n` or `\r\n`) is allowed and is not
sent. Any other value is refused with a `400` when the binding is created. A later replace with such a value is not refused, and every call
through the binding then answers `503` inside the computer until
`client.secrets.set(...)` replaces it again; the binding does not need remaking.

```python
computer_id = "vm-..."
token = client.secrets.set("GITHUB_TOKEN", "github_pat_...")
binding = client.credential_gateway.create(
    computer_id,
    secret_id=token.id,
    origin="https://api.github.com",
    path_prefix="/repos/example/project",
    methods=["GET"],
)
# Inside the computer, with any non-browser HTTP client:
#   curl -H "Authorization: Bearer $PLACEHOLDER" "$BASE_URL/repos/example/project/issues"
# where BASE_URL is binding.base_url and PLACEHOLDER is binding.placeholder.
client.credential_gateway.list(computer_id)  # policies and secret ids, never values
client.credential_gateway.delete(computer_id, binding.id)
```

Handles have the same three as `c.credential_gateway_bindings()`,
`c.create_credential_gateway_binding(...)` and
`c.delete_credential_gateway_binding(binding_id)`, and the async client has
them all with `await`. Members may list; only owners may create and revoke. A
computer may have up to eight bindings, each using a secret in the computer's
workspace or account scope. A binding never changes: revoke it and make
another. Revoking stops calls not yet sent to the provider; one already sent
may finish.

A model key works the same way. Anthropic's API takes its key in `x-api-key`,
so an Anthropic key binding uses `auth_header="x-api-key"`, and Claude Code (or
an Anthropic SDK) inside the computer uses it with
`ANTHROPIC_BASE_URL=<base_url>` and `ANTHROPIC_API_KEY=mandala-placeholder`:

```python
key = client.secrets.set("ANTHROPIC_API_KEY", "sk-ant-...")
claude = client.credential_gateway.create(
    computer_id,
    secret_id=key.id,
    origin="https://api.anthropic.com",
    path_prefix="/v1",
    methods=["POST"],
    auth_header="x-api-key",
)
# Inside the computer:
#   ANTHROPIC_BASE_URL=<claude.base_url> ANTHROPIC_API_KEY=mandala-placeholder claude
```

`binding.auth_header` is `"authorization"` or `"x-api-key"`, and reads
`"authorization"` from a platform that does not report it. Leaving
`auth_header` out (or `None`) sends nothing, and the platform uses
`"authorization"`.

Read `base_url` and `placeholder` from the binding rather than writing them
in. The path prefix matches at a `/` boundary, so `/repos/example` allows
`/repos/example/issues` but not `/repos/example-two`. Only non-browser HTTP
clients are supported: no redirects or WebSocket upgrades. Answers stream as
the provider sends them, server-sent events included. A request is limited to
7 MiB, an answer to 64 MiB and a call to 10 minutes. A call that fails
after it was sent may still have done its work at the provider, so check
before retrying. Use a narrowly scoped provider key: the gateway keeps the
secret out of the computer, not the allowed API calls out of the computer's
hands.

An empty `secret_id`, an `origin` that is not an exact `https://host` (with a
path, query, fragment, user, port or IP address), a `path_prefix` that is not a
canonical absolute path (`//`, `?`, `#`, `.` or `..` segments, spaces), or
`methods` that are not one to six distinct ones of `GET`, `HEAD`, `POST`,
`PUT`, `PATCH` and `DELETE`, or an `auth_header` other than `"authorization"`
and `"x-api-key"`, raise `ValueError` before any request. The
platform answers 400 for a secret not in the computer's scope, 403 where the
account cannot use the gateway (it needs an active account with a plan, a trial
or pay as you go), 409 `ConflictError` when the computer already has eight or is
changing workspace or host (with `reason: "contention"`: send it again) or when
its host cannot send `x-api-key` yet (`reason: "unsupported"`), and 503 when the
computer's host has no ready gateway.

### Secrets

The account keeps secrets — API keys, tokens, kubeconfigs — encrypted, and
delivers them into the computers bound to them. Values are **write-only**: no
route returns one, so every `Secret` this SDK hands back is a name, an id and a
`revision_id`, never the value.

```python
key = client.secrets.create("OPENAI_API_KEY", os.environ["OPENAI_API_KEY"])
listed = client.secrets.list()  # the account-wide scope
listed.secrets, listed.limits, listed.delivery

# Every change names the revision it read; a moved one is a ConflictError
# and nothing changed.
key = client.secrets.replace(key.id, "sk-new", revision_id=key.revision_id)
client.secrets.delete(key.id, revision_id=key.revision_id)  # required on a delete

# Create the name, or replace its value — reading the revision for you.
client.secrets.set("OPENAI_API_KEY", "sk-new")
```

A secret is account-wide unless it was created with `workspace_id`, and every
call takes `workspace_id` to name that scope; an API key confined to a workspace
works in that workspace only. Names are unique in a scope, ignoring ASCII case,
and a value is 1 to 4096 bytes of UTF-8. Owners may change secrets; members may
only read them. `set()` reads again and retries up to three times when the name
or its revision moves under it, and never re-sends a 503.

Bind secrets to a computer at create, or later, as an environment variable in
the desktop session or as a file under `/run/mandala-secrets/user/files`
(`/var/run/mandala-secrets/files` on macOS):

```python
key = client.secrets.set("OPENAI_API_KEY", os.environ["OPENAI_API_KEY"])
kube = client.secrets.set("KUBECONFIG", open(os.path.expanduser("~/.kube/config")).read())
# launch() returns once the values have landed, not just once it runs.
c = client.computers.launch(
    template="base",
    secrets=[
        {"secret_id": key.id, "env": "OPENAI_API_KEY"},
        {"secret_id": kube.id, "file": "kubeconfig"},
    ],
)

# A computer made without secrets is bound for the first time while STOPPED,
# and gets them when it starts. A restart does not deliver a first binding.
plain = client.computers.create(template="base", start=False)
plain.set_secrets([{"secret_id": key.id, "env": "OPENAI_API_KEY"}])
plain.start()
plain.wait_for_secrets()  # running comes a few seconds before the values land

# A bound computer's list is replaced whole, against the version read; the new
# values arrive when it next starts from stopped or, on Linux, restarts.
bound = c.secrets()
c.set_secrets([{"secret_id": key.id, "env": "OPENAI_API_KEY"}], version=bound.version)
```

A create always binds each secret's latest revision, so a create or launch
binding naming a `revision_id` raises `ValueError` before anything is sent, as
the platform would refuse it. `revision_id` is for a rebind with `set_secrets`.

A replaced value is sent to a running Linux computer asynchronously and on a
best-effort basis — to a file binding always, and to an environment binding for
new shells and every `exec`, plain or `desktop=True`, on images that support
it — and the answer does not say whether it landed. The computer does:

```python
c.refresh()
c.secret_bindings  # which secret, which revision, which variable or file
c.secrets_applied  # the receipt: generation, when, and each revision delivered
c.secrets_error  # why the last delivering start was stopped, or None
c.secrets_pending  # True, False, or None when the platform could not check
c.secrets_delivering  # True while values are on their way in; wait_for_secrets() waits on it
```

`secrets_pending` is three answers on purpose: `None` means unknown, and is
never folded into `False`. A start from stopped, or a restart on Linux, always
delivers the latest values. Starting a suspended computer delivers nothing: it
resumes with the values it already held. `stop()` then `start()` delivers the
latest but discards the suspended session. To keep its open work, resume it, save
the work to disk, and only then `restart()` it (on macOS, `stop()` and `start()`):
that ends the running programs.

A running macOS computer is never sent a new or replaced value, and `restart()`
on one raises `ConflictError` (`reason == "unsupported"`) while any secret is
bound: `stop()` then `start()` delivers the latest. A binding removed or renamed
there is deleted from the running computer at once.

Deleting a secret does not recall a value already delivered, but nothing more is
delivered after it, so a computer still bound to it cannot start again until the
binding is removed. Unbinding first does not save memory: a suspended session or
memory snapshot saved while the secret was bound can never be resumed or restored
after the delete. So before you delete the old secret of a suspended computer,
resume it and save the open work, then bind the new secret and restart it (on
macOS, `stop()` and `start()`). The restart ends the programs that were running:
resuming only gives you the chance to save. Nothing does the same for a memory
snapshot: it needs the old secret however the computer is rebound, so keep that
secret for as long as you may want to restore the snapshot. A computer whose
egress proxy signs in with the secret has every new connection refused until its
proxy is saved naming a secret that exists.

`mandala-py secrets list | set NAME | rm NAME` does the same from a shell; see
[the CLI](#the-mandala-py-cli).

### Activity and signals

Two read-only histories, neither of which wakes the guest:

```python
page = c.signals()  # a baseline at the current head, no history
page = c.signals(page.cursor)  # what the host observed since
for event in page.events:
    print(event["type"], event["data"])

history = c.activities()  # API requests against this computer, newest first
older = c.activities(history.next_cursor) if history.next_cursor else None
changes = c.activities(history.changes_cursor, changes=True)  # added or finished since
one = c.activity(history.items[0].activity_id)
links = c.activity_results(one.activity_id)  # retained results it produced
```

Signals are ephemeral observations — started, stopped, suspended, idle, a
background process exited — not durable history, and not proof a task
succeeded; a `gap` means some were missed and the cursor is a new head. Activity
is safe metadata about requests: no command, output or input text is kept, and
a row does not prove what the guest did. Both answer 503 rather than an empty
page when they cannot be read, so keep the checkpoint you had.

Both pages are read strictly, as the platform promises them: a page with a row
that is not an object, an event without its `cursor` and `type`, a signal
`gap` that is not an object, an activity without its `activity_id`, a result
without its `id`, or a `more`, `baseline`,
`gap`, `count_truncated` or `age_truncated` that is not a boolean raises
`MandalaError`. Before 0.13.0 such a row was dropped and such a flag read as
`False`, which is the reassuring answer and the wrong one: a replay that ends
early, or a truncated history that reads as whole.

### Readiness

`create()` returns as soon as the API does; the machine is starting, not ready.

- `wait_until_built()` — the computer no longer reads `building`: a cloned
  computer's disk has been copied, or a macOS computer's boot has ended. It
  returns at once for a computer that does not read `building`. On a macOS
  computer, returning does not mean it booted: a failed boot reads `stopped` or
  `suspended` and does not raise here, so check `status`, or use
  `wait_until_running()`, which does raise.
- `wait_until_running()` — the VM is up. The guest OS is still booting. Raises
  rather than waiting out the timeout on a failed build, or on a suspended,
  stopped or still-building computer the platform is holding nothing for — none
  of which becomes "running" on its own. A start it HAS admitted is waited for,
  since a boot reads as stopped and a resume as suspended until the guest
  process exists; so is a memory-snapshot fork, which reserves its RAM at the
  start of its disk copy and resumes itself at the end of it while reporting
  `building` throughout.
- `wait_for_guest()` — the guest agent answers. Linux and Windows both; the probe
  is `exit 0`, which bash and cmd.exe both have as a builtin. A failed start, or
  a stopped computer nobody is starting, is reported immediately. A suspended
  computer is different: the probe is an `exec()`, so it resumes the session as
  use normally does.
- `wait_for_secrets()` — the secrets bound to it have reached its desktop, though
  after a `restart()` it can return before they do. A computer runs, and its guest
  answers, a few seconds before they do. Returns at once when nothing is bound; a
  delivery that failed, or a stopped or suspended computer nobody is starting, is
  reported immediately.
- `wait_for_browser_proxy()` — its browsers have its
  [browser proxy](#a-proxy-for-the-browsers). Returns at once for a computer
  with none; a stopped computer nobody is starting is reported immediately.

Both waits read `running_ram_mb` to tell those apart, and treat its ABSENCE as
unknown rather than as zero: a host too old to report it, or one that could not
be reached, has not said nothing is coming. Waiting there costs a timeout;
refusing would cost a machine.

The last of those is about the agent, not the desktop, and the agent answers
first — on Windows by a wide margin, since it runs in session 0 and replies
before anyone has logged in. To wait for a desktop somebody could *use*, wait for
the event that says so:

```python
c.wait_for("computer.ready")
```

See [Events](#events), including why that returns at once on a computer that has
been up for an hour rather than waiting for something which has already happened.
Screenshotting in a loop until the picture looks right is what this replaces.

### Computers that are still being built

`create()` is instant, because a new computer's disk is an overlay on the golden
image — nothing is copied. A **clone** is not: cloning a computer copies its
whole disk, and cloning a snapshot copies it out of backup storage, collapsing a
whole incremental chain on the way. That runs for minutes.

So both clone calls return before the disk exists, with the computer in
`building`. It is listed and has an id you can navigate to, but there is nothing
to boot yet — starting, stopping, snapshotting or cloning it raises
`ConflictError` until the copy lands.

A macOS computer also reads `building` while it boots, after a create, a start, a
restart or a restore, all of which return before the boot is done
(`start(resume_only=True)` on a suspended Mac is the exception: it waits for the
computer to be running, and raises `ConflictError` if it does not come up). It
can take about five minutes, so on a macOS computer `wait_until_running()`,
`wait_for_guest()` and `launch()` wait up to 300 seconds by default. On any
other computer the defaults are 120, 180 and 180 seconds. `stopped` or
`suspended` after `building` means the boot failed, and those waits raise at
once.

```python
snap = c.snapshot()

c = client.snapshots.clone(snap.id)
c.is_building  # True
c.wait_until_built()  # minutes, for a large disk
c.start().wait_for_guest()
```

`c.clone()` is the other clone — the computer's disk as it is now, which needs
the source stopped — and comes back `building` the same way.

**A clone does not take its source's settings.** Either kind, a memory fork
included, has no idle-suspend override (a never-suspend `0` is not carried
over), no snapshot schedule, no end time, no browser proxy and no egress proxy.
It has no secrets bound either, unless a memory snapshot was cloned with
`inherit_secrets=True`. Set the ones you need again on the copy:

```python
copy = c.clone("experiment")
copy.wait_until_built()
copy.set_idle_suspend(0)
copy.set_schedule(enabled=True, hour=4, tz="America/Chicago")  # not on macOS
copy.set_browser_proxy({"server": "socks5://127.0.0.1:1080"})
copy.start()
```

If the copy fails the computer stays, so you can see it and reclaim the space it
took. It never becomes usable — delete it and clone again.

```python
if c.build_failed:
    print(c.build_error)  # e.g. "no space left on device"
    c.delete()
```

`wait_until_built()` raises rather than waiting out the timeout if the build
failed, and its `TimeoutError` means only that the wait stopped — the copy is
still going.

### Operations

Every accepted create, clone, start, stop, suspend, restart, snapshot restore,
resize, move and delete records a **lifecycle operation**, and its answer
carries the id: `computer.operation_id` after a create, a clone or any of those
calls on the handle, `client.snapshots.restore(snapshot_id).operation_id`,
`move.operation_id` on what `relocate` accepted, and
`c.delete(detailed=True).operation_id`. It is `None` where the
platform could not record one; the call happened either way.

```python
copy = c.clone("experiment")
if copy.operation_id:
    op = client.operations.wait(copy.operation_id)  # "succeeded", or raises
    print(op.kind, op.finished_at)
```

`wait` returns on `succeeded` and raises `OperationFailedError` on `failed`,
with the platform's `code` (`start_failed`, `build_failed`, `computer_gone`,
`move_failed`, `resize_not_applied`, `restore_failed`, `lost`, and more may be
added) and its sentence as `detail`. `restore_failed` is a snapshot restore that
was accepted before it ended and then did not finish. `resize_not_applied` is a
move that landed at the old size: the computer has moved, and a plain `resize`
finishes the job.

**`succeeded` is not a booted desktop.** It means the platform finished its step
— a started guest, a copied disk, a landed move. Most operations are already
`succeeded` when their call returns; a clone is `running` until its disk is
copied, a macOS create until its boot ends (`succeeded` even if the boot failed:
read the computer's status), a snapshot restore accepted before it finished until
it ends, and a move until it lands. A page of operations may show an unfinished
one as last observed; `operations.get()` brings it up to date. Keep
`wait_for_guest()` for a desktop that answers; see [Readiness](#readiness).

`client.operations.get(operation_id)` reads one, and
`client.operations.list(computer_id=..., idempotency_key=..., limit=...,
cursor=...)` pages through them newest first — pass `next_cursor` back as
`cursor`. An API key confined to a workspace sees only its computers'
operations, and anything else is a `NotFoundError`. The same calls made from
the dashboard are recorded and listed too, on the same terms, except a move.
The async client has the same three, awaited.

**Every lifecycle call sends an `Idempotency-Key`** — create, clone, start,
stop, suspend, restart, rename, resize, `set_idle_suspend`,
`set_browser_proxy`, `set_egress_proxy`, relocate, delete and a snapshot's restore and clone — a
fresh one per call unless you pass `idempotency_key=` yourself. The platform
records the call before carrying it out, so if its answer is lost (a timeout,
a dropped connection, a `5xx`) the exception carries the key as
`err.idempotency_key`: call the same method again with it and it is not done
twice — you get the first call's answer (without `vnc`; see below), a
`ConflictError` with `code: "idempotency_in_progress"` while it still runs, or
one with `code: "idempotency_outcome_unknown"` when the platform itself never
heard how it ended: then read the computer, or its operation, to see whether it
took effect — or find its operation with
`client.operations.list(idempotency_key=...)`. Keys last 24 hours, and a key
sent with different arguments is refused with a `422`.

After a `5xx`, look at `err.operation_id`. A `5xx` that names one is an unknown
outcome: the key is spent, and every resend answers `409
idempotency_outcome_unknown` — except a create or clone, whose key returns the
computer once the platform has learnt which one the call made — so read that
operation or the computer. A `5xx` that names none may have been refused before
the call was sent anywhere, which releases the key, and a resend under it is
carried out. So sending the same call again under the same key is safe after any
`5xx`; sending it under a new key is what can do it twice.

A replayed answer (`Idempotent-Replayed: true`) is the stored one with the
desktop credentials taken out: a replayed create, clone or rename comes back
with `vnc` set to `None`. `c.refresh()` fetches them.

A create or clone resent after its answer was lost, once the platform has
learnt which computer the first call made, is answered with that call's
operation rather than the computer; so is one whose answer was too large to
keep. The SDK reads the computer the operation names and returns it, as if the
answer had arrived. When the operation names no computer yet, it raises a
`MandalaError` naming the operation: read it with `client.operations.get()`.
A `409 idempotency_in_progress` to a create or clone that has already made its
computer names it as `err.computer_id`: read that computer rather than creating
another.

Keys are kept per credential scope. `operations.list(idempotency_key=...)` finds
only an operation that a credential of the same scope reserved: the same key
sent by another workspace's API key, or by a workspace's key when yours is
account-wide, is a different key and is not found.

### Snapshots

```python
snap = c.snapshot()  # disk; works while running (macOS: stop it first)
snap = c.snapshot(memory=True, name="before-upgrade")  # + live RAM, resumes without booting
client.snapshots.restore(snap.id)  # done when it returns (macOS: boot started, not finished)
ack = client.snapshots.restore(snap.id, wait=False)  # answers as soon as accepted
if ack.accepted and ack.operation_id:  # still running: wait on it yourself
    client.operations.wait(ack.operation_id, timeout=2700)
twin = client.snapshots.clone(snap.id)  # a fork, for memory snapshots
twin.wait_until_built()  # the disk is copied out of backup first
fresh = client.snapshots.clone(snap.id, memory=False)  # the disk alone, boots fresh
c.set_schedule(enabled=True, hour=4, tz="America/Chicago")
c.set_schedule(enabled=False)  # off, keeps the time
c.clear_schedule()  # removed entirely
```

**`restore()` is done when it returns.** A restore of a large snapshot or a long
chain can take tens of minutes, so the SDK asks the platform to answer `202` as
soon as it accepts one, then waits on the restore's operation (`timeout=2700`
seconds by default) and raises `OperationFailedError` if it fails (`code`
`restore_failed`, `lost`, ...). A platform that answers `200` has already
finished, except on a macOS computer: there the `200` comes once the restored
disk is in place and its boot has been started, not finished. The computer still
reads `building` and the boot can still fail, so poll it while it is `building`
(allow about five minutes, for example
`client.computers.get(id).wait_until_running(timeout=300)`); `stopped` or
`suspended` means the boot failed, and since a failed boot can also stay
`running`, confirm with a short `exec`. `wait=False` returns the answer as soon
as it lands, with `ack.accepted` saying whether the restore was still running.
The restore of a disk snapshot onto a Linux computer that holds secrets is
answered only once it has finished: with `wait=False` that can outlast the
client's own timeout and raise `RequestTimeoutError` while the restore carries
on, so retry only with `idempotency_key=err.idempotency_key`. A `202` with no
`operation_id` cannot be waited on: `wait=True` raises `OutcomeUnknownError`,
since the restore may still be running; read the computer. An error raised while
waiting carries the restore's `err.idempotency_key`; retry with
`restore(snap.id, idempotency_key=err.idempotency_key)`, never a new key, or a
second restore starts. A second restore of the same computer while one runs is a
`ConflictError`; retry it later.

A clone of a memory snapshot resumes the original's session, and is given an
identity of its own before its network comes up — its own MAC and address, its
name as hostname, a new machine ID and SSH host keys, and its own desktop
password — so it runs beside its source. If that cannot be done the copy is
left stopped rather than running as its source; starting it boots its disk
fresh.

A memory snapshot of a computer that **held secrets** is resumed only with
`inherit_secrets=True`: the copy holds the same credentials, bound to the same
secrets, and lands in the source's workspace. Without it the clone is built
from the disk instead, and
says so: check `twin.memory_dropped` (and `memory_dropped_reason`) before
assuming the session came across. It is the clone's answer, kept on that handle
through `wait_until_built()`; a computer fetched later with `computers.get()`
does not carry it.

**`snapshot()` waits for the capture, and the request does not.** A capture is
minutes, and scales with how much has been written to the disk — longer than one
HTTP request should be held open, so the platform answers `202` the moment it
accepts one and copies the disk afterwards. What comes back at that point is a
placeholder row in state `capturing`, carrying the id the snapshot will keep.
`snapshot()` polls the snapshot listing for that id and returns when it stops
reading `capturing` — it may read `pending` or already `durable` by then — which
is the point the snapshot can be restored, cloned or deleted. It does not wait
for `durable` — that is backup replication, and nothing is gated on it.

Every refusal is still immediate: a `ConflictError` for a capture already
running or a disk still being copied, a `PlanLimitError` for an allowance that
will not stretch, and a `ConflictError` with reason `"unavailable"` (409, not
transient) for a memory snapshot of a computer that is not running: start it,
then take the snapshot. A macOS computer must be stopped, with no saved session:
otherwise it is a `ConflictError` with `code` `not_stopped` and no `reason`, and
`memory=True` is refused there with a 422.

Admission adds one more, a 503 `UnavailableError`. Manual captures on one
account are admitted one at a time, so a capture asked for while another is
still being admitted is refused — `asyncio.gather()` over several computers'
`snapshot()` fails for all but one, so take them one after another. The same
503 answers when admission cannot be confirmed, and then the capture may have
started: look in `c.snapshots()` for a `capturing` row before retrying.

**Returning is the snapshot being usable, not the computer being free.** The
capture's claim on the *computer* is released only after the snapshot has been
pushed to backup storage — the step that turns `pending` into `durable` — so for
as long as that push runs, a second `c.snapshot()` and a
`c.delete(purge_snapshots=True)` are both still `ConflictError`. Restoring,
cloning and deleting the snapshot itself work from `pending`.

Pass `wait=False` to hold the id and poll on your own schedule:

```python
held = c.snapshot(name="before-upgrade", wait=False)
held.is_capturing  # True — and held.id is already the final id

while True:
    listed = c.snapshots()
    row = next((s for s in listed if s.id == held.id), None)
    if row is not None and not row.is_capturing:
        break
    if row is None and listed.is_complete:
        raise RuntimeError("the capture failed: no snapshot and no row")
    time.sleep(5)
```

That loop's `None` is a capture that failed: it leaves no snapshot and no row,
and the row's absence is the only thing there is to tell it from one still
running. Which is why `is_complete` is checked beside it — an absence read off
a listing the platform marked short is a row nobody could look for, and the
SDK's own waits refuse that reading for the same reason.

`snapshot()`'s two failures read differently for the same reason. A
`TimeoutError` means the *wait* stopped and not the capture — the id is in the
message and the snapshot is still coming. A `MandalaError` saying the capture
failed means the row went and nothing took its place; there is nothing to find
and no storage being held.

```python
try:
    snap = c.snapshot(name="before-upgrade", timeout=600)
except mc.TimeoutError:
    pass  # still capturing; poll c.snapshots() for the id in the message
```

A snapshot carries the shape it was captured at — `snap.os`, `snap.template`,
`snap.cpu`, `snap.ram_mb`, `snap.disk_gb`, `snap.resolution` — which is what a
`clone()` of it comes up as. That is the capture's shape and not the source
computer's current one, so a computer resized after the snapshot was taken
clones back to what it was. Read it before cloning if the size matters. A macOS
computer's snapshot does not record the screen: its `resolution` always reads
`1280x800x24`, so read the computer's own.

`c.schedule()`, `set_schedule()` and `clear_schedule()` answer a `Schedule`:
`enabled`, `hour` (0 to 23, in `tz`), `minute` and `tz` (an IANA zone, `"UTC"`
when none was set), with the platform's answer in `raw`. It is read strictly:
an answer missing a field, with an `enabled` that is not a boolean, an hour or
minute out of range, or no timezone raises `MandalaError`. Until 0.13.0 these
returned the answer as a plain `dict`. A macOS computer has no snapshot
schedule: all three, reading included, raise a `ConflictError` whose `reason` is
`unsupported_on_macos`, which never clears. Take its snapshots with
`c.snapshot()` while it is stopped with no saved session, and check `c.os`
before setting schedules over a list of computers.

`c.snapshot_schedule` is the same window carried on the computer itself, as the
platform's mapping, for a caller that already holds one and would rather not
spend a second call on `c.schedule()`. It is `None` on a computer that has no
schedule, which is not the same as one whose schedule is switched off, and
`c.schedule()` does not change it.

Disabling and clearing differ. `set_schedule(enabled=False)` keeps the chosen
time: `hour`, `minute` and `tz` left out keep the current schedule's values
(it reads the computer record first and sends its `snapshot_schedule` back,
since the platform stores the window whole; the read does not refresh your
handle, so a create's `start_error` survives it), so
`set_schedule(enabled=True)` switches it back on at the same time. Only a
computer with no schedule falls back to 04:00 UTC. (`c.schedule()` cannot tell
you which case you are in: it answers a computer with no schedule as a disabled
00:00 UTC one. `snapshot_schedule` being `None` after `c.refresh()` can.)
`clear_schedule()` returns
the computer to never having had a schedule.

The schedule describes the *window* and nothing else — there is no `last_run`.
For "when did my backups last run", read the snapshots, which carry real capture
times; `auto` marks the ones the scheduler took:

```python
backups = [s for s in c.snapshots() if s.auto]  # or s.is_scheduled
last = max((s.created_at for s in backups), default=None)
if last is None:
    print("no automatic backup has ever run")
```

An old newest snapshot on a stopped or suspended computer that has not been used
is not a missed backup: nothing is captured until its disk changes. A late window
can carry the next day's date, and a time already past when you set it is first
captured tomorrow.

`auto` also marks the only snapshots retention will age out — retention never
removes ones you take yourself. `client.snapshots.delete(snap.id)` is
how one goes by hand.

#### Deleting one

**`delete()` waits for the snapshot to be gone, and the request does not.**
`DELETE /snapshots/{id}` answers `202` with the snapshot's row the moment the
deletion is accepted and destroys it afterwards — detaching every dependent
snapshot, committing the index and walking both the local files and the bucket
objects scales with the chain and with how much is stored, which is the same
reason a capture no longer happens inside its request.

What `delete()` polls is the row's **absence**. There is no state that means
deleted, so the id leaving the listing is the deletion having finished, and it
is the only thing that says so. Later snapshots in the same chain are
unaffected either way.

```python
client.snapshots.delete(snap.id)  # returns when the row is gone
```

The poll asks with `include_unfinished=True`, and that is load-bearing: once the
dependents are detached the row is marked `deleting`, and a bare listing leaves
those out — polling without it would call a stalled deletion a finished one.

Every refusal is still immediate and still the exception it always was: a
`NotFoundError` for no such snapshot, a `ConflictError` for a capture reading
through it, for a clone or a migration holding it, and for a deletion of this id
already running. That last one is an answer about progress rather than a fault —
the first deletion is still working, and a second `delete()` against a row whose
deletion stalled is accepted and finishes the job. An `UnavailableError` (503)
means a host that holds, or may hold, a copy of the snapshot did not answer:
nothing was deleted, so send it again shortly. Repeating a snapshot delete is
safe, though `is_transient()` answers `False` here as for any 503 on a change.

A listing the platform marks incomplete is not read at all, in either
direction: a row missing because a hypervisor could not be reached looks exactly
like a row that has gone, so the poll keeps asking rather than calling that a
deletion. If the wait runs out having only ever seen short answers, the
`TimeoutError` says so instead of guessing.

**A row that stays is one that stalled**, which is the opposite polarity to a
capture, where a failure leaves no row at all. `TimeoutError` names the state
the row was left in, because the two stalls have different remedies:

* `deleting` — the dependents are off and the stored objects are still going, or
  stopped. The platform retries these itself, about every fifteen minutes, and
  deleting the id again asks for the same work by hand.
* the state it had before — the deletion never reached the point where it marks
  the row. The snapshot is intact, and this one is *not* on that sweep: it is
  what a dependent that is itself being deleted does, since it cannot be
  detached, so the delete fails after the `202`. Deleting a chain one link at a
  time — which is what waiting for each row does — never meets it.

Pass `wait=False` to hold the id and poll on your own schedule:

```python
client.snapshots.delete(snap.id, wait=False)

while True:
    listed = client.snapshots.list(include_unfinished=True)
    # `is_complete` before the absence, for the reason above: a row missing from
    # a listing the platform marked short is a row nobody could look for.
    if listed.is_complete and not any(s.id == snap.id for s in listed):
        break
    time.sleep(5)
```

#### How long they are kept

A schedule says when snapshots are taken and not how long they survive. That is
your plan's, account-wide, and read-only:

```python
r = client.snapshots.retention()
print(f"keeps {r.daily} daily, {r.weekly} weekly, {r.monthly} monthly")
```

What survives is the newest automatic snapshot in each of the last `daily` days
**that have one**, and likewise for ISO weeks and calendar months — periods that
contain a capture, not periods on the calendar, so a computer switched off for a
month still has the history it had. Boundaries are cut in UTC whatever timezone
the schedule runs in. A zero turns that tier off.

**Moving to a smaller paid plan deletes snapshots.** The smaller window applies
at once: within about an hour the automatic snapshots outside it are deleted and
cannot be recovered. Take one by hand of anything you need before you switch.

An account on no plan, or on a trial, reads all three as zero; pay as you go
keeps 7 daily. When a subscription lapses, the snapshots it already has are not
deleted at once: a plan that kept more than 7 daily goes on applying its window
for at least 30 more days, and the account's owners are emailed the date it ends.
After that the last 7 daily ones are kept, or what a smaller plan bought in the
meantime keeps. If that smaller plan lapses too before the emailed date, the
date does not move and no new email is sent, so what it kept can go less than 30
days after its own lapse. That is a grace period, not a guarantee, and
`retention()` does not report it.

The window belongs to the account and is applied per computer: two computers on
`7/4/12` keep up to twenty-three snapshots each, not twenty-three between them.
Taking one by hand is how you keep something past it. Retention is not the only
way one can go: a pay-as-you-go account whose balance has been used up for 30
days may, after a warning, have its computers and all their snapshots deleted,
these included.

#### Orphans

Snapshots outlive the computers they came from, so an ordinary account's listing
contains rows whose `computer_id` resolves to nothing. Those carry
`orphaned=True`, and it decides which of the two operations still works: `clone`
builds a new computer out of the snapshot alone and is fine, while `restore`
puts the disk back on a source that no longer exists.

`include_unfinished=True` widens a listing to deletions that began and did not
finish. Nothing can be restored or cloned from one, but they still hold objects
and still count against storage — so it is the flag for a question about storage rather
than about what you can act on.

#### Deleting a computer, and its snapshots

Deleting a computer keeps its snapshots by default; they become the orphans
above. Destroying them with it is opt-in, and bound to what you were shown:

```python
held = c.snapshot_holdings()
print(held.count, held.size_bytes)

if held.count == 2:  # you looked, and decided
    c.delete(purge_snapshots=True, expect=held.fingerprint)
```

`snapshot_holdings()` is not a listing — the snapshots themselves come from
`c.snapshots()`, and the two routes answer different shapes deliberately. What
it has that a listing cannot give you is `fingerprint`, which names that exact
set and cannot be computed from the rows. It is the only interlock on an
irreversible operation: the daemon refuses the sweep if a capture has landed
since you read it.

Which is why the fingerprint must not be fetched on the line above the delete.
That binds the purge to whatever the set is *now* rather than to what anybody
agreed to, and the race it exists for is precisely a capture that finishes
between the decision and the call. A stale one raises `ConflictError` and
destroys nothing. Purging without one raises `ValueError` before any request is
made — the platform itself allows an unguarded purge, for callers that have no
way to read the holdings, and this SDK has one call away.

`delete()` returns how many snapshots went with the computer, or `None` when the
platform did not say. `None` rather than `0`: reporting "nothing was destroyed"
because the server was quiet is the one wrong answer worth going out of the way
to avoid.

A purge wants the whole answer, which `detailed=True` returns as a
`ComputerDeletion`: the platform answers 202 with `ok` false when work remains
queued, says whether the computer's deletion is confirmed (`computer_deleted`,
`None` when unknown), and tallies the selected copies in `purge` — confirmed,
queued, failed, unknown, and any new copies it did not select.

```python
done = c.delete(purge_snapshots=True, expect=held.fingerprint, detailed=True)
if not done.ok or (done.purge and not done.purge.complete):
    print(done.error, done.purge)  # read the holdings again before any retry
```

A purge partly refused is a `ConflictError`; one whose outcome is unknown is a
503 `UnavailableError`. Neither is replayed for you, and neither is safe to send
again without reading `snapshot_holdings()` first.

### Account quota

`client.account.read()` returns a frozen `AccountQuota`: instantaneous plan
ceilings, per-computer maxima, capabilities, consumption and remaining headroom.
It uses one read-only `GET /account` with no selectors. Viewer access is enough,
and workspace-scoped keys receive the same **account-wide aggregates**. Use
[`client.usage.read()`](#usage) for historical metering instead.

```python
from mandala_computer import Client

with Client() as client:  # MANDALA_API_KEY
    quota = client.account.read()
    print(quota.plan.label, quota.observed_at, "(advisory)")
    if quota.complete.computers:
        print("Configured vCPU headroom:", quota.remaining.configured_vcpu)
        print("Running/reserved RAM headroom (MB):", quota.remaining.running_or_reserved_ram_mb)
    else:
        print("Current computer consumption and headroom are unknown.")
    if quota.complete.snapshots:
        print("Indexed snapshot byte headroom:", quota.remaining.snapshot_storage_bytes)
    else:
        print("Current snapshot consumption and headroom are unknown.")
```

The async client has the same models and checks:

```python
import asyncio
from mandala_computer import AsyncClient


async def main():
    async with AsyncClient() as client:
        quota = await client.account.read()
        if quota.complete.computers:
            print("Configured vCPU headroom:", quota.remaining.configured_vcpu)
        else:
            print("Current computer headroom is unknown.")


asyncio.run(main())
```

`complete.computers` and `complete.snapshots` are independent. An incomplete
group has explicit `None` for **every** related `usage` and `remaining` field;
the other group and verified plan ceilings remain usable. A complete empty
inventory has numeric zeros. Missing or malformed required fields raise
`MandalaError`; the SDK never turns them into an empty account. Unknown future
fields remain available in `raw`.

`capabilities.windows` says whether this account may create Windows computers,
which come only from an administrator's grant to the account, never from a
plan.
`capabilities.macos` says whether this account may create macOS computers
(`os == "macos"`), which are available on request rather than with a plan; the
account's Mac holds at most two, stopped and suspended ones included, which the
remaining kept-computers figure does not take into account. It reads `False`
against a platform that does not send it.

Configured vCPU and disk GB include all kept computers, including stopped ones;
disk is provisioned capacity, not filesystem occupancy. Running/reserved RAM MB
includes pending reservations and excludes released stopped RAM. The separate
running/reserved computer and vCPU totals describe that active subset. Snapshot
storage is **indexed stored bytes**, including pending/deleting rows and stored
copies during handover; it excludes in-flight capture reservations. Its remaining
bytes do not predict whether a new capture will be admitted.

Zero ceilings, including a no-plan account, are real limits. Retained resources
can exceed a ceiling: usage stays visible and remaining headroom is clamped at
zero. `advisory` is always true. `observed_at` is the UTC collection completion
time, not a consistency token; concurrent changes can make it stale immediately.
The read creates no reservation, promises no later operation will fit, and is
not a check of host capacity. Read again for a fresh observation. Both clients
use their existing transport and context-manager lifetimes; cancelling the async
read cancels its transport request.

### Audit log

`client.account.audit_log` reads the account's audit log: who did what on the
account, newest first, for as many days as `retention_days` says (90). Sign-ins,
a member's password and two-factor changes (`password.*`, `two_factor.*`),
members, API keys and OAuth apps, SSH keys, desktop credentials reissued after a
leak (`desktop_credentials.rotated`), secrets, workspaces, webhooks, public
URLs, computer lifecycle, snapshots, schedules, plan changes, account policy
changes, an account closure being requested, cancelled or started
(`account.closure_requested`, `account.closure_cancelled`,
`account.closure_started`), artifacts and retained results the platform removed
early from a full store (`result.evicted`), what else the platform did on its
own, such as suspending or stopping a computer because the account was over its
plan, had no plan or ran out of credit (`computer.suspended_over_plan`,
`computer.stopped_no_plan`, `computer.suspended_out_of_credit`), and every
action Mandala staff take on the account, except viewing the small screen
thumbnails in their list of computers.

An entry for something a person did names them (id and email at the time), how
they authenticated and their role. The address it came from (`actor.ip`) is
recorded, when it was known, only on the account they were working in: a change
that is also written to their other accounts, such as a password change, has
`None` there (an older entry may have one), and `password.reset` always has
`None`. An entry for something Mandala staff did from their console has a stable
`op_…` label as `actor.id`, and its `actor.email` and `actor.ip` are `None`. An
entry the platform wrote on its own, such as `result.evicted`,
`computer.suspended_over_plan` or `account.closure_started`, names no person:
its `actor.type` is `system`, `actor.id` says which part of the platform it was,
and `actor.email` and `actor.ip` are `None`. Every entry carries the result, and
the target when there is one. Entries never hold content; what a computer was
asked to do interactively is in its activity history.

Owners only, with an account-wide credential: a member, a viewer, or a key
confined to a workspace or to computers is refused with
`PermissionDeniedError`. A log that cannot be read right now is an
`UnavailableError` (503), never an empty page.

```python
from datetime import datetime, timedelta, timezone

from mandala_computer import Client

with Client() as client:
    since = datetime.now(timezone.utc) - timedelta(days=7)
    cursor = None
    while True:
        page = client.account.audit_log.list(since=since, action="computer.*", cursor=cursor)
        if not page.complete:
            print("entries are known to be missing:", page.gaps)
        for e in page.entries:
            print(e.time, e.actor.email or e.actor.id, e.action, e.target, e.result)
        cursor = page.next_cursor
        if cursor is None:
            break
```

Filters are `since`/`until` (or `from_`/`to`: an aware `datetime`, an RFC 3339
timestamp with a zone, a `date`, or a `YYYY-MM-DD` string), `actor` (a user id,
email, key id or staff `op_…` label), `action` (exact, or a prefix ending in
`.*`) and `target`; `limit` is 1 to 200 (default 50). A cursor belongs to the
filters it came back with, so send the same ones with it. Read `complete` before
relying on an absence: when it is `False`, `gaps` says when entries are known to
be missing. Each gap's `reason` is `store-unavailable` (entries could not be
written when they happened; ones still waiting are written later and the gap
goes away, so a gap that stays means they will never appear),
`row-limit-refused` (the oldest refused entries were removed because the account
passed its ceiling), `row-limit-sign-ins` or `row-limit-switches` (no refused
entry was left to remove, so the oldest sign-ins or account switches were
removed) or `row-limit` (none of those was left either, so the oldest other
entries were removed; an older `row-limit` gap can include sign-ins). Treat the
set as open. At most the 20 most recently ended gaps are listed, plus one for
entries still waiting to be written; when 20 are listed there may be others, so
ask again with a narrower `from_`/`to` and skip gaps already seen.

`export()` takes the same filters and answers an `AuditLogExport` of up to
10,000 entries as CSV (the default) or JSON Lines (`format="jsonl"`): the
`content` bytes, `text`, `next_cursor` for the next batch, `complete`
(`False` unless the platform said the window is whole) and `filename` (the
name the platform gave the file, such as `audit-log.csv`, or `None`). Each export is itself
recorded on the log. `client.account.audit_log` on `AsyncClient` has the same
two methods, awaited.

```python
out = client.account.audit_log.export(since="2026-12-01", format="jsonl")
with open("audit.jsonl", "wb") as f:
    f.write(out.content)
```

### Account closure

`client.account.closure()` reads whether an owner has asked for the account to
be closed, and when it will be deleted. `client.account.cancel_closure()`
cancels a scheduled closure, so the account is kept. `AsyncClient` has the
same two methods.

There is no call that asks for a closure, on purpose. An owner does that in
the dashboard, after signing in and proving who they are again, so an API key
or a connected app cannot start the deletion of an account. From the request
the account has seven days: it works as usual, except that nothing new can be
bought for it and its subscription does not renew, every owner is emailed, and
any owner can cancel. At `purge_at` everything in the account is deleted.

```python
closure = client.account.closure()
if closure.status == "scheduled":
    print(f"deleted at {closure.purge_at}; asked for by {closure.requested_by}")
    if closure.cancellable:
        kept = client.account.cancel_closure()
        print("the account is kept; renewal:", kept.renewal)
```

`status` is `none` (the account is not being closed, and `requested_at`,
`requested_by` and `purge_at` are `None`), `scheduled`, or `in_progress` (the
deletion has started and cannot be cancelled; it removes every API key at
once, so a key rarely reads this value). Treat a status you do not know as
being closed, never as `none`. `purge_at` is seven days after the request, in
UTC; it can move later, never earlier. `cancellable` is `True` only while
`scheduled`.

`cancel_closure()` takes no arguments. Nothing in the account was deleted, and
nothing is. Its answer is an `AccountClosureCancelled`: the closure with
`status` `none`, plus `renewal`, which says what became of the subscription's
renewal:

| `renewal` | Meaning |
|---|---|
| `restored` | The closure request had stopped renewal, and it is back on. |
| `pending` | Renewal is being turned back on, and the platform keeps trying. The Billing page shows when it is done. |
| `ended` | The subscription ended while the closure was scheduled, so there was nothing to turn back on. Choose a plan to continue. |
| `unchanged` | The request had not changed renewal (no subscription, or one that was already set to end), so billing is as it was. |

Every owner is emailed that the closure was cancelled, and by whom. The
cancellation is on the [audit log](#audit-log) as `account.closure_cancelled`,
as the request was as `account.closure_requested`.

Both calls are for owners, with an account-wide credential: a member, a
viewer, or a key confined to a workspace or to computers is refused with
`PermissionDeniedError`. The other refusals are told apart by the error's
`code`:

| Error | `code` | Meaning |
|---|---|---|
| `NotFoundError` | `ACCOUNT_CLOSURE_DISABLED` | Either call. Closing an account from the dashboard is not offered here, so no closure can be scheduled; accounts are then closed by asking Mandala in writing. |
| `NotFoundError` | `ACCOUNT_CLOSURE_NOT_REQUESTED` | The cancel. The account is not scheduled to be closed, so there is nothing to cancel. |
| `ConflictError` | `ACCOUNT_CLOSURE_IN_PROGRESS` | The cancel. The deletion has started and can no longer be cancelled; waiting does not change that. Contact Mandala support if it was a mistake. |
| `UnavailableError` (503) | none | The cancel. The cancellation could not be recorded, so nothing was changed and the closure is still scheduled. Send it again. |

The cancel is never sent twice for you. An answer to it that the SDK cannot
read is a `MandalaError`, not a cancellation: read `closure()` to see where the
account stands.

### Account policy

`client.account.policy()` reads the account's policy switches: restrictions an
owner turns on for everyone on the account, every API key and every connected
app. `client.account.update_policy(...)` turns them on or off. `AsyncClient`
has the same two methods.

```python
policy = client.account.policy()
print(policy.disable_agent, policy.disable_snapshot_schedules, policy.require_mfa)

policy = client.account.update_policy(disable_snapshot_schedules=True)
if policy.pending:
    # Hosts still to confirm, by switch: read the policy again to see it clear.
    print("waiting on", policy.pending)
```

| Switch | When on |
|---|---|
| `disable_agent` | Every built-in agent path is refused (`PermissionDeniedError`, `code` `AGENT_DISABLED_BY_POLICY`) before anything is sent to a model provider. A run already going stops at its next model call. |
| `disable_snapshot_schedules` | Setting a snapshot schedule is refused (`SNAPSHOT_SCHEDULES_DISABLED_BY_POLICY`), and the schedules already set take no snapshot. Manual snapshots still work, and a schedule can still be deleted. |
| `require_mfa` | Anyone on the account without two-factor authentication is refused by every credential of theirs (`MFA_REQUIRED`), and their SSH keys are refused on the account's computers, until they set it up in the dashboard, under Settings, Security. Turning it on can end every saved desktop URL: see below. |

Any role can read the switches, so a member whose call was refused can see
why. `locked_by_operator` lists the switches Mandala set, which only Mandala
support can turn off. `pending` names a switch the hosts have not all
confirmed yet, with how many have not; today only `disable_snapshot_schedules`
can be there, after it is turned on or off.

Turning `require_mfa` on while anyone on the account has no two-factor
authentication reissues the desktop credentials (`vnc.token` and
`vnc.view_token`) of every computer on the account. Saved desktop and terminal
URLs and every `embed_url` you have published stop working at once, and a
desktop or terminal already open closes when its computer is reissued. Read each
computer again for fresh ones. Guest tokens already issued end too, and no new
one is issued for ten minutes. The same happens later, while the switch is on,
if somebody on the account turns theirs off or has it removed. Nothing is
reissued when everyone already has it.

`update_policy()` sends only the switches you name. Naming none, or a value
that is not a real `bool`, is a `ValueError` before anything is sent. It is for
owners, with an account-wide credential: a member, a viewer, or a key confined
to a workspace or to computers is refused with `PermissionDeniedError`. The
other refusals change nothing in the request:

| Error | `code` | Meaning |
|---|---|---|
| `PermissionDeniedError` | `POLICY_LOCKED` | The switch was set by Mandala (`locked_by_operator`), so only Mandala support can turn it off. |
| `PermissionDeniedError` | `MFA_NOT_ENROLLED` | Turning `require_mfa` on needs two-factor authentication set up for the person making the change first. |
| `UnavailableError` (503) | none | The change could not be written to the audit trail, so nothing was applied. Send it again. |

Every change is on the [audit log](#audit-log) as a `policy.changed` entry, one
per switch that moved.

### Who you are, and API keys

`client.account.whoami()` answers who the client's credential is: the person
it was issued to, the account and role it acts with (the role as it is now,
not as it was when the key was minted), the workspace it is confined to, and
the key itself. It needs no permission and any role, and a suspended account
can ask it — `account.status` is how such a caller finds out why nothing else
works. A key confined to a workspace is not told who the account's people are:
`who.user.email` and `who.user.name`, and `who.account.name` and
`who.account.plan`, are `None` for one (the plan is still on
`client.account.read()`).

```python
with Client() as client:
    who = client.account.whoami()
    print(who.user.email, who.account.name, who.role)
    print(f"confined to {who.workspace.name}" if who.workspace else "account-wide")

    keys = client.api_keys.list()  # newest first; never a raw key
    ci = client.api_keys.create(name="ci")
    new_key = ci.key  # shown ONCE: store it now
    revoked = client.api_keys.revoke(ci.id)
    for hook in revoked.webhooks or []:  # made through that key, and still sending
        client.webhooks.update(hook.id, enabled=False)
    for u in revoked.public_urls or []:  # made or changed through that key, and still served
        # or client.public_urls.delete(u.computer_id, u.id)
        client.public_urls.update(u.computer_id, u.id, access="private")

    agent = client.api_keys.create(  # the shape for a key handed to an agent
        name="agent", expires_in_hours=24, computer_ids=["vm-0123456789ab"]
    )
    print(agent.expires_at, agent.computer_ids)
```

**A key can expire and be limited to computers.** `expires_at` (an aware
`datetime` or an RFC 3339 string with a time zone, at most 366 days ahead) or
`expires_in_hours` (above 0, at most 8784) sets the expiry; `computer_ids` limits
the key to 1 to 50 computers. A key past its expiry is refused with
`AuthenticationError` (`API key expired`). A key that expires can mint keys only
if they expire no later than it does: one minted with no expiry gets the minting
key's expiry, and asking for a later one raises `PermissionDeniedError`. A key limited to computers answers
`NotFoundError` for any other computer, and `PermissionDeniedError` with no
`reason` on a route the limit rules out, such as webhooks and API keys.

A key that expires gets nothing that would outlive it. Computers read with one
have no `vnc`, so it has no desktop, terminal or event connection: `c.events()`
and `c.wait_for()` raise `MandalaError` at once saying so, and a key with no
expiry is what those need. Without a session policy, or with one whose `max_duration_seconds`
runs past the key's own expiry, `create_browser_connection` is a `400`: give it a
`BrowserSessionPolicy` within that lifetime.

`mandala-py api-keys create` takes the same limits as `--expires-in HOURS`,
`--expires-at TIME` and `--computer ID`, and `api-keys list` shows them.

**Every `api_keys` call needs the calling key to be allowed to manage keys.**
That permission is off for every key until its holder turns it on in a signed-in
dashboard session (Settings → Credentials → API keys → the key's menu → **Allow
managing keys**), and no API call turns it on. Without it each call raises
`PermissionDeniedError` whose message says exactly that. A key minted here never
has the permission — asking for one is refused, so the SDK has no argument for it
— so a leaked manage-keys key cannot pass the permission on. The SSH keys added
through a key are removed when it is revoked. The plain keys it minted DO keep
working after it is revoked: find them by `minted_by_key_id` and revoke them too
(the dashboard can do this in one step).

Webhook subscriptions and public URLs made through the key are left as they are;
the answer lists them in `webhooks` and `public_urls` (`None` when the answer
did not say).

Revoking a key also stops two things its answer does not list. Guest tokens end
at once on every computer the key could reach, and none is issued there for ten
minutes. For a key that had already expired, both count from its expiry:
revoking it later does not end the tokens issued since. Agent schedules that act
as the key (it created them, or last changed them) pause with `paused_reason`
`credential`, until you `resume` them with another key, which they then act as.
To rotate a key without pausing them, change each schedule with the new key
first, for example `client.agent_schedules.update(s.id, prompt=s.prompt)`, and
then revoke the old one. Read the schedules just before
(`client.agent_schedules.list()`): the update writes the value you send over any
newer edit. The new key must not expire or be limited to computers.

Reach follows the key: its holder's own keys only (anybody else's answers like
an id that does not exist, `NotFoundError`), and a key confined to a workspace
lists, mints and revokes only keys confined to that same workspace. Omitting
`workspace_id` on `create` mints into the caller's own scope; a workspace-scoped
key naming any other scope raises `PermissionDeniedError`. Listing needs the
viewer role, minting and revoking the member role. A key may revoke itself; the
call that does so is the last it makes. A mint answered 503 is not retried: it
may have happened, so list and revoke rather than send it again. `AsyncClient`
has the same methods, awaited.

### Workspaces

A workspace partitions the account's computers: a key confined to one reaches
that workspace's computers only, and a computer's `workspace_id` names the
workspace it is in.

```python
for ws in client.workspaces.list():  # oldest first
    print(ws.id, ws.name)
ws = client.workspaces.get("wsp-0123456789ab")
for m in client.workspaces.members(ws.id):  # the account's accepted members
    print(m.email, m.role, "sign-in suspended:", m.suspended, "waiting for seat:", m.seat_suspended)

acme = client.workspaces.create("customer-acme")
client.workspaces.rename(acme.id, "customer-acme-prod")
print(client.workspaces.delete(acme.id).revoked_keys, "keys revoked")
```

Creating, renaming and deleting need an owner's account-wide key; a key
confined to a workspace is refused them with `PermissionDeniedError`. Deleting
a workspace REVOKES every API key confined to it, whoever holds it, and
`revoked_keys` says how many. Only an empty workspace can be deleted: one that
still holds computers or active secrets is refused with `ConflictError` (409)
saying how many, and nothing is deleted or revoked. Move the computers with
`computer.move_to_workspace(destination_id)` or delete them, and explicitly delete the active
secrets before retrying. An active-secret refusal has `reason="unsupported"`
and is not retried automatically. Deleted
secrets do not block workspace deletion; one that a computer, credential
gateway or egress proxy still uses keeps counting toward the account's limit of
1000 secrets until nothing uses it, and one nothing uses frees its place at
once. If the platform cannot confirm the workspace is
empty, the answer is
`UnavailableError` (503), also with nothing deleted; try again shortly.

Deleting a workspace also deletes the webhook subscriptions confined to it
(those created with a key scoped to it), in the same step, with every delivery
record they hold, pending ones included. The answer does not count them, and
account-wide subscriptions are untouched; a refused delete removes none. If they
need to be kept or recreated, list them first with `client.webhooks.list()`
using a key scoped to that workspace.

A key confined to a workspace lists that one workspace and no other, and `get`
of any other id raises `NotFoundError`, the same as one that does not exist (so
does a deleted workspace a computer's `workspace_id` still names). `members()`
is the whole account's accepted-member roster: each member's account role
applies to every workspace. A key confined to a workspace cannot list it:
`PermissionDeniedError` (403). `AsyncClient` has the same methods, awaited.

The roster includes members who cannot currently use the account.
`WorkspaceMember.suspended` means a global sign-in suspension;
`seat_suspended` means the accepted member is waiting for a plan seat. These
flags are independent, and appearing in the roster does not guarantee access.
`seat_suspended` is `True` or `False` when supplied by the server, or `None`
(unknown) when an older server omits it. A supplied non-boolean value, including
`null`, raises `MandalaError`. The original response remains in `raw`.

An account-wide key can create a computer in a workspace, and list one
workspace's computers, without a key confined to it:

```python
c = client.computers.create(template="base", workspace_id="wsp-0123456789ab")
ci = client.computers.list(workspace_id="wsp-0123456789ab")
loose = client.computers.list(workspace_id="unassigned")  # in no workspace
```

`launch()` and `ephemeral()` take `workspace_id` too. A create in a workspace
names its `secrets` (and an egress proxy's `credentials_secret_id`) from that
workspace's scope: its own secrets and the account-wide ones. Without
`workspace_id` nothing changes: a key confined to a workspace creates and lists
in it, and an account-wide key creates in none and lists everything. A
workspace the key cannot reach (another account's, one that does not exist, or
any but its own for a confined key) raises `NotFoundError`, and so does
`"unassigned"` from a confined key. The listing filter combines with `state`.

To change an existing computer's workspace, supply the destination explicitly:

```python
c = client.computers.get("vm-...")
c.move_to_workspace("wsp-0123456789ab")  # returns this same Computer, updated
c.move_to_workspace(None)  # explicitly unassign it
# With AsyncClient: await c.move_to_workspace("wsp-0123456789ab")
```

This calls `PUT /computers/{id}/workspace` with `{"workspace_id": ID}` or
`{"workspace_id": null}`. It needs a member or owner's **account-wide credential**;
a workspace-confined credential is refused even for its own workspace or
unassignment. The destination must belong to the same account. Unlike the listing
filter, this SDK method takes `None` to unassign; `"unassigned"`, empty strings,
names and malformed IDs are refused locally. Omitting the argument is an error.

The computer must be stopped, without a saved session, snapshots, secret bindings
or proxy credentials. The method performs no cleanup: it never stops a computer,
discards a session, removes bindings or deletes snapshots. Server refusals keep
their structured errors and leave the cached computer unchanged. Only a valid
200 response containing this computer at the requested destination updates the
handle. After an uncertain result, read the computer with `refresh()` before
deciding whether to try again. This method has no idempotency-key option and does
not use a saved workspace default.

### Usage

What the account has used: running hours weighted by cores and memory, and
storage held over time. Use this to monitor resource use across a batch of
computers. On a subscription these measurements add no usage charge; AI-credit
usage is separate. On pay as you go they are what compute and disk are priced
from, and `credits.read()` is the record of what was charged.

```python
u = client.usage.read()

print(f"{u.usage.vcpu_hours} vCPU-hours since {u.from_}")
for c in u.usage.computers:
    print(f"  {c.name or c.id}{' (deleted)' if c.gone else ''}  {c.run_hours}h")
```

With no arguments the window is the account's **current billing period so far, up
to its most recent 62 days**. A longer period (an annual plan, a long trial) is
measured over only its last 62 days: `period` still reports the whole period.
Name both bounds to inspect a period that has closed:

```python
from datetime import datetime, timezone

client.usage.read(
    since=datetime(2026, 7, 1, tzinfo=timezone.utc),
    until=datetime(2026, 8, 1, tzinfo=timezone.utc),
)
```

One window at a time, and at most 62 days of it: every hypervisor replays its
ledger a day at a time to answer, so a longer window that you name is refused
rather than quietly shortened (only the default window is capped). Records reach
back 399 days, so an older period is read by naming both bounds rather than by
widening one. And send `since` **with** `until` when the period has closed —
`until` on its own is measured from the current period's start, which is after
it.

`since` and `until` are sent as `from` and `to`; the other spelling exists
because `from` is a Python keyword. `from_=` and `to=` are accepted too, as the
same two bounds under the wire's names — `client.usage.read(from_=..., to=...)`
— and naming one bound both ways raises `TypeError`. Both take an **aware** `datetime` or an RFC
3339 string carrying a zone — `"2026-08-01T00:00:00Z"`, not
`"2026-08-01T00:00:00"`. A naive datetime is refused rather than rendered,
because the zone that would have to be assumed is not necessarily yours, and a
window silently shifted by a few hours is the worst possible failure on the one
call used to compare usage across periods.

**Read `degraded` and `unmetered` before you use the numbers.** Every figure is a
sum across the hypervisors your computers are on, so a host that did not
contribute does not leave a hole you could notice — it leaves a total that is
quietly too small.

```python
if u.degraded or u.unmetered:
    # Short, and saying so. `degraded`: some history could not be read (a later
    # read may recover it) or was written off (it never clears); `unmetered`: a
    # host running a daemon older than the meter, which retrying does not fix.
    print("these totals may be low — do not treat them as complete usage")
```

This is why the call returns rather than raising, unlike a partial listing below:
the caveat travels on the same object, so it cannot be missed the way a missing
row can — and neither shortfall is guaranteed to clear by retrying.

macOS computers are not in these figures: their hours, disk and snapshots are left
out of every total and of `usage.computers`, and neither flag is set for it. Where
a Mac is charged for on pay as you go, it is by the UTC day, as a `compute` entry
in `client.credits.read()`.

Two more fields worth knowing:

- `reported_through` — the last UTC day whose usage has settled for metering, as a
  contiguous prefix. Not a caveat on the totals, which are live and true through
  `to`; settlement does not imply a usage charge on a subscription.
  `None` while none of the window has settled.
- `breakdown` — `False` when the API key is scoped to a workspace. Usage is
  metered per **account**, so `usage.computers` would name computers
  outside such a key's scope and the platform withholds it; the account-wide
  totals still arrive. The tuple is empty either way, and this flag is what tells
  "no metered computers ran" (macOS computers are never listed) from "this key may
  not see which did".

The async client reads it the same way:

```python
u = await client.usage.read()
```

### AI credits

The Mandala AI credits a [funded agent run](#letting-the-platform-drive) spends:
the balance, the lots it is made of, the plan's grant this period, and the
journal, newest first. Every amount is integer **micros** — 1,000,000 is one
dollar — and already includes the platform's markup on model usage.

```python
credits = client.credits.read()
print(f"${credits.available_micros / 1_000_000:.2f} available")
for lot in credits.lots:
    print(f"  {lot.kind}: {lot.remaining_micros} micros until {lot.expires_at}")
```

`available_micros` is the balance minus debt, the credits held for model calls in
progress, and pay-as-you-go compute priced but not yet charged. It can be
negative — a model call that overruns the balance creates debt, which future
grants and top-ups settle first — and it is zero while `frozen` is `True` (no
plan, or a suspended account; the credits are kept but still expire). Moving to a
smaller plan, or a plan ending after an upgrade in the same period, can add a
`clawback` entry and leave debt. Monthly plan grants expire at the end of the
billing period; top-ups 12 months after purchase. After a renewal, the new
period's grant is issued once its invoice is paid, usually about an hour later,
and not while the payment is declined: until then `credits.grant.granted_micros`
is 0 and only other credit, such as a top-up, funds a run. An invoice paid after
its period has ended issues nothing.

The journal comes a page at a time. Pass a page's `next_before` as `before=` for
the next, older one, until it is `None`; `limit=` is 1 to 100 entries a page
(the platform's default is 50). Entries recorded after the first page do not
shift the pages behind it. Each entry's `kind` (`credit`, `debit`, `expire`,
`clawback`, `debt_settle`, and `compute` on pay as you go) says which way its
never-negative `amount_micros` moves the balance, so do not sum entries without
reading it.

```python
page = client.credits.read(limit=100)
while True:
    for entry in page.entries:
        print(entry.created_at, entry.kind, entry.amount_micros, entry.run_id or "")
    if page.next_before is None:
        break
    page = client.credits.read(before=page.next_before, limit=100)
```

The ledger is the whole account's, so a key confined to a workspace is refused
with `PermissionDeniedError`; every role can read it, and so can an account with
no plan. Reading it never issues or expires anything. The decode is strict: a
ledger with an amount, a flag or a list this client cannot read raises
`MandalaError` rather than reporting it as nothing.

`billing_mode` says how the account pays: `"subscription"`, `"trial"`, `"payg"`
or `"none"`, an open set. Pay as you go is not offered to every account. On it,
`burn_micros_per_hour` is what the account's computers cost an hour now, macOS
computers left out (they are charged by the UTC day), and `runway_seconds` how
long the balance lasts with that burn and any Mac's daily charge, `0` once it has
run out. Each is `None` on any other mode and from a platform that does not send
them. One `compute` entry is one host's share of one day, so add them up to get
the day. A positive runway does not promise a start: a start below the larger of
$0.25 and a quarter of an hour of what it starts raises
`InsufficientBalanceError`.

### Partial listings

`client.templates.list()` returns a `Listing[Template]` with an HTTP 200 warning
when its catalogue is incomplete. It takes no `allow_partial` flag and includes
no stub rows for missing templates. Check `is_complete`: `incomplete=0` still
means partial, including an empty catalogue. See the
[template catalogue documentation](#your-own-templates).

`client.computers.list()`, `client.snapshots.list()` and `client.builds.list()`
fan out across every hypervisor holding something of yours, so one that cannot
be reached makes the answer incomplete. By default the platform refuses to send
it and this raises `UnavailableError` — because a short list is not a smaller
truth. It reads exactly like the missing computers were deleted, and the obvious
next thing a script does with a computer that has disappeared is tidy up after
it.

```python
computers = client.computers.list(allow_partial=True)
if not computers.is_complete:
    ...  # do not treat anything absent from this as deleted
```

The return is a `Listing`, which is a `list` — everything written against the
old return type still works. What it adds is `is_complete`, and `incomplete` for
the count. Branch on `is_complete`, never on the number: `incomplete` is what
the platform's placement cache could account for, and it is legitimately `0`,
because a computer created during the outage was never cached against the host
now holding it.

Rows the platform could not read come back marked rather than omitted —
`c.unreachable` on a computer, `s.unreachable` on a snapshot. A marked computer
carries the identity the platform has on record — `name`, `os`, `template`, its
size, `workspace_id`, `created_at`, `state` — and nothing only its host knows,
so `status` and `resolution` read `""` rather than anything true. A marked
snapshot is still an id and the flag. `c.snapshots()` keeps them for that reason
even though they cannot be attributed to a computer: dropping them would remove
precisely the markers saying the answer is short, and then report a confident
count.

A marked row says the host did not answer *this request*. It is not a statement
about the machine, which is most likely running exactly as it was.

`c.screen` raises on such a row rather than deriving numbers from an absent
resolution. The default this SDK falls back to elsewhere is a claim about what
an older server's computers actually render at; here no server answered, and a
coordinate space for a desktop nobody read is the one wrong answer worth
refusing to give.

Builds are the exception, and the reason to read `is_complete` there rather than
the rows. A short build listing has no marked rows at all — the platform knows
which hypervisors may hold an account's builds (which decides whether an
unreachable one fails the listing), but not which builds each still holds, so
the missing ones are simply absent and `incomplete` is `0` rather than a
count. An outage and an account
that has never built anything are the same rows; only the `Listing` tells them
apart.

Marked *snapshot* rows are an account-wide key's alone. A key scoped to one
workspace gets none: naming the missing ids means reading them out of a
placement cache with no workspace column, which would hand a confined credential
ids from the workspaces it is confined away from. With such a key,
`is_complete` is the only signal on a snapshot listing (and it cannot list
builds at all: every `builds` method is a 403 for it). Computers are the
exception since the platform started keeping its own record of them — that
record has the workspace column the cache lacks, so it can name a scoped key's
missing computers without crossing the scope.

### Lifecycle states

`c.state` is the platform's own record of whether a computer exists, which is a
different question from `c.status` — what its host says it is doing. It reads
`""` on a single computer, because a fetch is served by the machine's own host
and a response at all means live; it is a listing row's field.

| `state` | |
| --- | --- |
| `live` | a host lists it |
| `unreachable` | no host answered for it, *this request* |
| `deleting` | a delete was sent and has not been answered |
| `deleted` | a delete that was answered — terminal, with `c.deleted_at` |
| `lost` | an operator wrote off the host while the computer was unreachable — terminal, with `c.lost_at` |

`state=` narrows the listing to one of them:

```python
for c in client.computers.list(state="deleted"):
    print(c.name, c.deleted_at)
```

The two terminal states are the reason this parameter exists. A plain listing is
every computer that exists or may exist — `live`, `unreachable` and `deleting` —
so a computer that was deleted a week ago is simply not in it, and "it is not in
the list" has never been the same statement as "it was deleted". `deleted` and
`lost` rows are answered from the platform's record alone, since no host has
them to list, and naming the state is the only way they are ever shown.

`state="unreachable"` needs `allow_partial=True` beside it. The platform marks
any listing holding one of those rows short, and this surface fails closed on
that mark whatever was asked for — so the one narrowing that looks like it
should not need the flag is the one that cannot do without it. The two terminal
states need nothing: no host was asked, so there is no outage to acknowledge.

The vocabulary is the platform's rather than this SDK's: a state added upstream
is sent as given, and one that does not exist comes back as the platform's own
400 naming the ones that do.

`c.status` is a closed set of six: `running`, `stopped`, `suspended`,
`building` (its disk is being copied, or it is a macOS computer that is
booting), `build-failed` and `half-removed`. The last is a computer whose
deletion stopped partway and took its disk with it: its files were partly
removed, every call that needs a disk is refused, it will never start again,
and deleting it again is what clears it. `wait_until_running()`,
`wait_for_guest()`, `wait_for_secrets()`, `wait_for_browser_proxy()`,
`wait_for_egress_proxy()` and `launch()` raise on it at once rather than
waiting out their timeout. Treat a status outside the six as not startable, not as
`stopped`.

A `running` computer can be held paused by its host to recover disk space with
its status still `running`. `c.host_paused` is then a `HostPaused` — `reason`
(`disk_low`, `disk_emergency`, `disk_full` or `disk_recovery`) and `since` —
and screenshots, input and commands stall or fail meanwhile. It resumes by
itself once the host has space, and the field goes back to `None`; nothing
needs doing. A stop meanwhile discards the paused session, and starting it
again is refused with a `503` while the host is still low on disk space.

A `stopped` computer whose last run its host ended for want of memory has
`c.out_of_memory` set to an `OutOfMemory` — `reason` (`memory_limit`: it used
more of the host's memory than it is allowed; `host_memory`: the host as a
whole ran out and this computer was the one stopped) and `at`. Its disk is
intact; whatever was only in its memory is lost. It can be started again at
once, and the field goes back to `None` when it is. Not every host reports this.

### Files

One file in or out of the guest, no shell involved — the way a credential
reaches a `.env` without echoing it through a command line:

```python
written = c.write_file("/home/user/app/.env", "API_TOKEN=hunter2\n")  # bytes, or None
report = c.read_file("/home/user/report.csv")
```

`write_file()` returns how many bytes the platform says it wrote, or `None` if
it did not say — never what was sent, which would claim everything landed.

The default `overwrite=True` writes directly to the path: an existing file is
truncated as the body starts, and a failed or cut-off upload leaves only the
bytes that arrived there. Use `overwrite=False`, or `upload_file()`, when a
partial file must never appear at the path.

`read_file()` answers **bytes**, because a guest file is not promised to be
text and decoding one that is not would put replacement characters at the SDK
boundary for every caller, including the one reading a tarball. When you know
it is text, `read_text_file()` is the same request with the decode done:

```python
hostname = c.read_text_file("/etc/hostname")
```

That decode is `errors="replace"`, so it never raises on a file that turns out
not to be text — the same bargain `ExecResult.stdout_text` makes, and
acceptable for the same reason: the caller asked for text, and the bytes are
one call away.

Guest paths are absolute; a relative path is refused before the request is
made, because nothing about a transfer runs in a shell with a working
directory. A transfer resumes a suspended computer, like any other use, and a
resume consumes running capacity. Pass `no_wake=True` to any transfer to require a running
computer instead: one that is not running raises `ComputerNotRunningError`, a
`ConflictError` that is not transient, since only a start changes it.

A macOS computer has no file transfer: every call in this section raises a
`ConflictError` whose `reason` is `unsupported_on_macos`, running or not, and
waiting does not change it. Use `exec()` to read or write files there.

```python
try:
    log = c.read_file("/var/log/app.log", no_wake=True)
except mc.ComputerNotRunningError:
    log = None  # stopped or suspended, and left that way
```

`list_directory()` lists one directory of a running computer — names, types and
regular-file sizes — without resuming it. It is bounded, not paged: a large
directory answers `truncated=True` with an unordered sample, and the way to see
more is a narrower directory. Linux images with `/usr/bin/python3` only.

```python
listing = c.list_directory("/home/user/Desktop")
for entry in listing.entries:
    print(entry.type, entry.name, entry.size_bytes)
```

A write replaces whatever is at the path. Pass `overwrite=False` to create the
file only if nothing is there:

```python
try:
    c.write_file("/home/user/app/config.toml", "debug = false\n", overwrite=False)
except mc.FileExistsError:
    pass  # something was already there, and this call wrote nothing
```

A path that is taken raises `FileExistsError` — a `ConflictError` whose
`reason` is `"exists"`, and also Python's built-in `FileExistsError`. It is not
transient: waiting does not change it. Create-only is for Linux computers; a
Windows computer refuses it with a 400. A host that cannot do it yet answers a
`ConflictError` with `reason` `"unsupported"`, and one whose support could not
be confirmed an `UnavailableError`. In every one of those cases this request
wrote nothing. A create-only 409 with no usable reason (a body that
could not be read, or JSON without a string `reason`) raises
`CreateOnlyConflictError`, a `ConflictError` with `reason` `None` that is not
transient either. It does not say the path is taken and is not Python's
built-in `FileExistsError`: read the path to find out what is there before
deciding.

"Nothing written" is about the request that was refused. If an earlier attempt
lost its response, it may have written the file itself, and the retry then
meets that file: read it and compare before choosing another path or
overwriting.

**One request moves at most 64 MiB**, and that is a limit on the request rather
than on the file. An oversized write is refused locally, before anything is
sent, with `FileTooLargeError` — the platform's own class for a 413, with
`status` 413 — which is also a `ValueError`, as this refusal always was. An
oversized `read_file()` raises `FileTooLargeError` too, which is a signpost
rather than a dead end. Keep one write under five minutes and one read under ten,
with no 60-second stall: on a slow link use `upload_file()` (Linux) or
`download_file()` with a smaller `part_size`.

#### A window of a file

`download_file()` is how a file of any size comes off a computer, and
`read_file_part()` is the single window underneath it:

```python
c.download_file("/home/user/out.tar", "out.tar")  # 2 GB, a part at a time

# Or into anything writable. A handle you opened is a handle you close —
# `download_file` deliberately does not close one it did not open.
with open("out.tar", "wb") as open_handle:
    c.download_file("/home/user/out.tar", open_handle)

tail = c.read_file_part("/var/log/build.log", offset=-4096)  # the last 4 KiB
head = c.read_file_part("/home/user/out.tar", length=512)  # the first 512 B
```

`offset` counts from the start of the file, or from its end when it is
negative — the reading Python gives an index, and the one `Range: bytes=-N`
has. A tail takes no `length`: it is already anchored at both ends.

**Asking for more than one request moves is not an error, and you can get fewer
bytes than you asked for on a success.** The platform trims the window rather
than refusing it, precisely because a caller cannot know the ceiling before
asking — so the `FilePart` that comes back is the authority on what arrived and
where to ask from next, never the numbers passed in:

```python
path = "/home/user/out.tar"
part = c.read_file_part(path, offset=0, length=1 << 20)
part.data  # the bytes
part.offset  # where they start in the file
part.total  # the file's length
part.end  # the offset to ask from next
part.at_end  # whether there is anything left to ask for
```

Which end gets trimmed follows the end you anchored: a window counted from the
start keeps its start, a tail keeps its end. An over-long tail is still the tail
of the file, never the middle of it.

Two answers worth recognizing. A window naming no byte the file has raises
`RangeNotSatisfiableError`, whose `size` is the file's real length so the retry
does not have to guess — and it is how an *empty* file answers every window,
which is why `download_file()` reads a zero there as an empty file rather than a
failure. A file whose length the guest cannot report — a `/proc` entry, where
the seek says 0 and the bytes are there anyway — has no positions to name, so
the platform sends the whole thing and ignores the range; `partial` is `False`,
`total` is `None`, and `at_end` is `True`, because everything there was arrived.

`download_file()` does not open a local path until the first window has landed
*and been checked*, so a download that is refused leaves whatever was there
alone — opening for write is destructive on its own, and "nothing was written"
is no comfort to a file that was truncated on the way to an exception.

A file that **grows** while it is read is followed to its new end: appending
leaves the windows already read where they were, so that is still one file. A
file that **shrinks** raises, because it is not. Either the next window falls
off the new end — a `RangeNotSatisfiableError` — or it lands inside it and the
length it reports has dropped, which is a `MandalaError` naming both. The
alternative is two files spliced at whatever offset the change landed on, under
a byte count that looks perfectly reasonable.

### Optional retries for reads

Retries are off by default. Set the same option on `Client` or `AsyncClient`:

```python
client = Client(retries={"idempotent": 2})  # up to two additional attempts per read
```

`idempotent` must be a nonnegative integer; zero keeps a single attempt. The
client copies this setting at construction. Only GET and HEAD can retry, on
connection failures or HTTP 502, 503 and 504 — save one refusal of the calls
that start an agent run, at the end of this section. The legacy PID output poll is
excluded because reading it advances a shared cursor. HTTP 429 is never retried,
including when its error body is interrupted; `RateLimitError.retry_after` still
carries a usable server delay. Other statuses and local validation, decoding,
size or integrity failures do not permit retries.

Caller-owned httpx clients keep their redirect, response-hook and authentication
behavior. A returned response is retryable only if every request in its history
is safe. Automatic redirects, response hooks and configured authentication can
consume a response before httpx returns it to the SDK. If an attempt fails
before that return, and any of those mechanisms were enabled before dispatch,
the SDK cannot establish the received status, headers and history and does not
retry that failure. This applies to ordinary, retained and SSE reads. Without
those mechanisms, connection-error retries remain available; the SDK's ordinary
Authorization header does not disable them.
Proxy tunnel failures reported as `httpx.ProxyError` are terminal because their
response status and headers are unavailable to the SDK.
A native `httpx.WriteError` before a response is returned is also terminal:
HTTP/2 can receive headers before an acknowledgement write fails. Write failures
while reading an already returned response still follow its status and delay
rules.

Backoff starts at 250 ms, doubles after each failure, and caps at 30 seconds.
A valid `Retry-After` is a lower bound on that delay, including HTTP dates and
zero. Very large valid delays never fall back to a shorter wait. Cancellation
and timeout failures end the operation. An explicit caller
`timeout_cap`, such as a wait helper's remaining budget, shrinks by monotonic
elapsed time across attempts and backoff; a retry that cannot fit is not made.
Without a budget, one retry waits at most 60 seconds (the default request
timeout). Either way, a wait that will not fit raises the platform's own error,
such as the `UnavailableError` with its `retry_after`, rather than a timeout:
the platform did answer, and said when to ask again.
Ordinary httpx connect/read/write/pool timeouts remain phase-specific and do
**not** impose a total wall-clock deadline on a read or its retries.

Finite JSON, listings, files and retained downloads buffer each complete attempt
before returning anything. An interrupted read discards its partial bytes and
closes its response before retrying from the beginning; retained size and hash
checks still apply. An SSE GET can retry only before its first application event
is exposed. After that event, failures end the stream without replay. Desktop
websocket reconnection behavior is unchanged.

POST, PUT, PATCH and DELETE are never retried, even on a connection failure.
A lost answer does not prove a mutation did not happen: another create or exec
can duplicate work. Creates, template preparation, retained publication and POST
agent streams therefore remain single attempts. Check an uncertain mutation's
outcome explicitly before deciding what to do next.

One answer is the exception, and only on the calls that start an agent run —
`agent()`, `agent_stream()`, `agent_once()`, `start_agent_run()` and
`agent_runs.start()`, sync and async. During a platform update they are refused
with HTTP 503 and `"reason": "draining"` at the top of the body, before anything
starts, and with `retries` set that refusal is sent again after its
`Retry-After`, counted against the same `idempotent` attempts and under the same
cap on one wait. Nothing else they meet is: not a connection failure, not a 502
or 504, not any other 503, and not a draining refusal reached through a
redirect, which answers a different request than the one sent. Without
`retries` the refusal is raised, as everything else is.

### Errors

Everything the platform answers with derives from `MandalaError`. An argument
this SDK refuses before it sends anything does not — see [below](#refused-before-it-was-sent).

| Exception | When |
|---|---|
| `AuthenticationError` | 401 — a credential was refused |
| `PlanLimitError` | 402 — plan caps: count, size, RAM/disk pools, OS; no plan, or a trial's limits (see `code`, below) |
| `InsufficientBalanceError` | 402 `INSUFFICIENT_BALANCE`, a `PlanLimitError` — on pay as you go, the credit balance is too low to start this; `projected_micros` and `required_micros` say what counted and what it needed |
| `ModelProviderError` | 402, 404 or 413 on the agent routes whose message starts with `model API: ` — the model provider refused the call; a 402 is about the account behind `model_key`, not the plan |
| `InsufficientCreditsError` | 402 on the agent routes carrying `top_up_url` — a funded run (no `model_key`) your Mandala AI credits could not start |
| `PermissionDeniedError` | 403 — the credential is valid but lacks the role, membership or permission (such as a key's permission to manage keys), or the account or person is suspended |
| `NotFoundError` | 404 — no such computer, snapshot, guest file, or route |
| `MethodNotAllowedError` | 405 — method unsupported; see `allow` |
| `ConflictError` | 409 — refused for the state something is in; `reason` says whether waiting helps |
| `MoveRequiredError` | 409 — the size needs a host that can run it |
| `FileExistsError` | 409 `exists` — a create-only upload found its path taken |
| `CreateOnlyConflictError` | 409 — a create-only upload refused with no readable reason |
| `ComputerNotRunningError` | 409 — a `no_wake` transfer found the computer stopped or suspended |
| `FileTooLargeError` | 413 — past what one request carries. A file over 64 MiB: ask for a window. A clipboard over 128 KiB: there is no window to ask for |
| `RangeNotSatisfiableError` | 416 — that window names no byte the file has; `size` says how long it is |
| `RateLimitError` | 429 — too many requests; retry after `retry_after` |
| `UnavailableError` | 503 — something could not answer now; retry a read, but a change may or may not have happened |
| `GatewayTimeoutError` | 504/524 — a deadline passed: the platform's own (a window action or an artifact or result operation, with a message) or a proxy's; the work may have happened or may carry on (not for `agent_once()`, whose run is stopped) |
| `OriginResponseError` | 520 — it was reached; the exchange broke on the way back |
| `OriginUnreachableError` | 521-523 — a proxy could not reach it; the outcome is unknown, so read state before repeating a change (not in `is_transient`) |
| `OriginTLSError` | 525/526 — a certificate the two cannot agree on; report it |
| `APIError` | any other unsuccessful response |
| `ConnectionError` | the request never completed: DNS, refused socket, broken TLS — except the case below |
| `ConnectionInterruptedError` | the request was dispatched and the answer was lost, including a request that outran the client's timeout (`RequestTimeoutError`); resend under its `idempotency_key`, do not replay a create under a new one |
| `TimeoutError` | a `wait_*` helper gave up; a request timeout is also a `TimeoutError`, through `RequestTimeoutError` |

Every `APIError` exposes optional `request_id`, `allow` and `www_authenticate`
properties, and `code` and `operation_id` read off the body: `code` is a word a
program may branch on (such as `idempotency_in_progress` or
`idempotency_outcome_unknown`), and `operation_id` names the operation a keyed
call's `5xx` or `409` reserved. Each is `None` when the body has none. `request_id` uses a nonblank `X-Request-ID` response header first,
then a nonblank top-level `request_id` in the body. It is an opaque diagnostic,
not an idempotency key. HEAD errors and unreadable error bodies can still carry
header metadata; older servers and connection failures may supply none. `allow`
and `www_authenticate` preserve the received headers and are never inferred from
the body. A 405 does not trigger an automatic method change or retry.

A `RateLimitError` also carries the platform's budget headers: `limit`,
`remaining` and `reset` are `RateLimit-Limit`, `RateLimit-Remaining` and
`RateLimit-Reset` (seconds until the budget refills), each `None` when absent.
The platform sends the same three on successful answers, and the SDK does not
surface those; read them with an `httpx` event hook on the `http_client` you pass:

```python
import httpx
import mandala_computer as mc


def budget(response: httpx.Response) -> None:
    left = response.headers.get("RateLimit-Remaining")
    # A proxy can fold two values into one header ("100, 100"); an exception
    # raised here escapes httpx.send as a bare error, even after a POST ran.
    if left is not None and left.strip().isdigit() and int(left) < 50:
        print(f"rate budget low: {left} left")


client = mc.Client(http_client=httpx.Client(event_hooks={"response": [budget]}))
```

A response hook on the `http_client` turns off the SDK's opt-in retries of
connection failures that happen before a response is seen (see
[Optional retries for reads](#optional-retries-for-reads)): a hook can read a
response before httpx hands it back, so the SDK can no longer tell whether one
arrived.

Replace the ID below with an existing computer's ID.

```python
import mandala_computer as mc

with mc.Client() as client:
    try:
        computer = client.computers.get("vm-0a1b2c3d4e5f")
        computer.read_file("/tmp/report.txt")
    except mc.APIError as error:
        print(
            error.status,
            str(error),
            {
                "request_id": error.request_id,
                "reason": error.reason,
                "allow": error.allow,
                "www_authenticate": error.www_authenticate,
                "retry_after": error.retry_after,  # seconds, when supplied
            },
        )
        raise
```

A missing guest file uses the existing `NotFoundError`, just like a missing
computer or route, with the response's own message. Permission failures retain
the status the server sent.

For 401, `reason` may say `missing`, `invalid` or `revoked`; unknown string values
are retained too. A nested finite chat error exposes its string message and
reason while `body` keeps the entire envelope, including usage, steps and native
agent evidence. A valid top-level reason takes precedence over a nested one.
An unclassified 401, including a model-provider refusal, does not by itself
identify which credential failed. Check the supplied classification and challenge
before changing credentials, and inspect recorded work before starting another
run. No 401, 402, 403, 404 or 405 is transient, even with a contradictory reason.
Nested run reasons never grant replay permission. `AgentFailed.raw` keeps the
complete error frame; thrown stream errors expose its request ID and preserve
`error.agent` accounting, without turning frame reasons or the successful
stream's headers into retry advice. Sync and async clients expose the same fields.

For your own WebSocket client, use the returned `events_url` and the controlling
credential, `vnc.token`: where `vnc.subprotocol_auth` is `True`, without any
`token` in the URL and with that credential offered as a `mandala.auth.`
subprotocol beside `mandala.v1` (see
[Showing somebody the desktop](#showing-somebody-the-desktop)). Opening it as
returned, with `?token=`, is deprecated and refused from 2027-01-11. An
`EventStream` or `AsyncEventStream` built on a URL callable of your own can
answer a `SocketTarget(url, subprotocol_auth, credential)` rather than a bare
string, so that it gets the same handling.
A REST Bearer key alone is insufficient; a REST call to
the events path returns guidance to use `events_url`.

**401, 403 and 402 can arrive at the end of a wait, not only at the start.**
Authorization is not settled once per request: the API rechecks it after the
waits inside a call and before each further piece of work, so a key revoked, a
membership removed, a role dropped, an account suspended or a plan downgraded
while a call was in flight comes back as one of those three even though the same
call was authorized when it was sent. Two consequences worth writing code for.
None of the three is a transport failure — `is_transient()` answers `False`, and
repeating the request unchanged gets the same answer. And the refusal is about
the credential rather than the resource: a 401 here does not mean the computer is
gone. Where the work is a durable write the API refuses before writing, so a
`403` on a create, a move, a webhook or a template publish leaves nothing behind;
the exception is the agent loop, whose completed steps stand (see
[Letting the platform drive](#letting-the-platform-drive)).

<a name="refused-before-it-was-sent"></a>
**An argument refused before it was sent is not a `MandalaError`.** Nothing left
the process when you get one, and there is no status behind it to name: text
that is not a string, a `"false"` where a flag takes `True` or `False`, a
duration that is not a finite number, a count that is not a whole one, a `size`
that contradicts the `template` beside it. Most of those raise `ValueError`.
Four whose wording predates that rule raise `TypeError` — a pointer coordinate,
a schedule's `hour` and `minute`, an idle-suspend minute count, and a download
window's `offset` and `length` — so `except (ValueError, TypeError)` is the
catch that covers all of it. It sits outside the table above deliberately: this
is a mistake in your own code rather than something the platform said. One
refusal is both: a `write_file()` body over 64 MiB raises `FileTooLargeError`,
the class the platform's own 413 arrives as, and that local one is also a
`ValueError`.

`PlanLimitError`'s message names the limit that was hit.

Its `code` says which kind of refusal it was, and so do those of the other
statuses on a trial, a macOS computer, encrypted storage and the account's
policy. None of these has a class of its own, and none is `is_transient()`:

| `code` | Status | Means |
|---|---|---|
| `PLAN_REQUIRED` | 402 | no plan, or the trial has ended: choose a plan |
| `TRIAL_LIMIT` | 402 | the trial does not allow this: a clone, a snapshot, another template or size, a proxy, a longer idle window |
| `TRIAL_CREATES_USED` | 402 | the trial has launched all the computers it may |
| `TRIAL_CREATE_PENDING` | 409 | the trial's computer is still being created. It clears by itself: wait for that computer. Do not create again on a timer, which could make a second one |
| `TRIAL_FULL` | 503 | every trial slot is taken. Nothing was sent and nothing used up, so send it again after `retry_after` |
| `TRIAL_UNAVAILABLE` | 503 | trials are paused right now. Nothing was sent and nothing used up. `trial_unavailable(err)` tells this and `TRIAL_FULL` apart from every other 503 |
| `STORAGE_OVER_PLAN` | 402 | the account stores more than its plan allows: a create, clone, start, restart, restore or resume (including a call that would wake a suspended computer) is refused until it fits again. Delete snapshots or computers, or choose a larger plan |
| `MACOS_LICENCE_REQUIRED` | 403 | a macOS computer asked to start, restart, restore or resume, or a clone of a computer or snapshot on a Mac, on an account that has not accepted Apple's macOS licence: an owner accepts it on the Billing page, then the same request succeeds |
| `MACOS_PLAN_REQUIRED` | 403 | a macOS computer asked to come up on an account whose plan macOS does not run on (it runs on pay as you go and the Internal plan). Final until the plan changes: sending it again does not help |
| `host_full` | 503 | a macOS create, or a clone of a computer or snapshot on a Mac, when the account's Mac is full: it holds at most two computers, stopped, suspended and building ones included, and keeps each one's memory aside until it is deleted. Nothing was created. Sending it again, stopping or suspending does not help: delete one of the account's macOS computers (never the one being cloned; keep the snapshots if you are cloning one) or, for a create when fewer than two exist, ask for less `ram_mb`. Deleting a computer frees only its own `ram_mb`: if that and the memory already free come to less than the snapshot's `ram_mb`, its clone is refused again, and it can take deleting both computers, so compare the sizes before deleting. When memory is what is short, the message says how much is free; when the Mac already holds two computers, it does not. A full Mac can also refuse a create with no `code` |
| `store_not_encrypted` | 409 | a create or clone would have placed a new computer on a host not verified right now as encrypting its storage. Nothing was done. A create sent again (same idempotency key) may be placed on another host, so try once or twice, not in a loop; a clone's source is unchanged, and a later retry may work once its host is verified again, or contact support |
| `store_not_encrypted` | 503 | `builds.start()`: no builder verified as encrypting its storage is taking builds right now. Nothing was sent and no build was charged; sending the same build again later may work (raised as `UnavailableError`, with `code` set) |
| `MFA_REQUIRED` | 403 | the account requires two-factor authentication and the person this credential acts for has not set it up. It carries `reason` `revoked`, but no new credential is needed: they set it up in the dashboard, under Settings, Security, and the same credential works again |
| `AGENT_DISABLED_BY_POLICY` | 403 | the built-in agent is turned off for the account (`disable_agent`, see [Account policy](#account-policy)); nothing was sent to a model provider |
| `SNAPSHOT_SCHEDULES_DISABLED_BY_POLICY` | 403 | snapshot schedules are turned off for the account (`disable_snapshot_schedules`); manual snapshots still work |

`MoveRequiredError` is a 409 that does **not** clear, and it is a subclass
of `ConflictError` so that an `except ConflictError` written before it existed
still catches it. It means the size asked for is more RAM than the host this
computer is on can run — and the host will not grow, so the same request answers
the same way for as long as the computer is where it is. `move_possible` is the
branch: `True` means somewhere else in the region can run that size and
`relocate()` takes the offer up, `False` means nowhere can and the size is the
thing to change. See [Growing past the host](#growing-past-the-host).

`ConnectionInterruptedError` is a `ConnectionError` that does **not** mean the
request never left, and it is a subclass of `ConnectionError` so that an
`except ConnectionError` written before it existed still catches it. It means
the request was dispatched and the answer was lost — a socket reset while the
body was being read, a protocol error on the way back. The platform may have
acted. Do not replay a create on the strength of it; check whether the first
attempt took effect. `is_transient` says no, matching `MoveRequiredError` under
`ConflictError`.

A request that outran the client's timeout is one of these too:
`RequestTimeoutError`, a `ConnectionInterruptedError` as in the TypeScript SDK,
because a deadline that fires says nothing about whether the request went out.
It is also a `TimeoutError`, so `except TimeoutError` written before it existed
still catches it. A `wait_*` helper that gives up raises a plain `TimeoutError`
instead, so `except mc.RequestTimeoutError` tells the two apart. An error
status that arrived before its body timed out is not one: it is raised as that
status's own error (a 403 as `PermissionDeniedError`, a 409 as
`ConflictError`), with the timeout as its cause.

`FileTooLargeError` and `RangeNotSatisfiableError` are the two size statuses,
and each has a next move attached, which is why neither is a bare `APIError`.
A 413 on a **file** means the ceiling applies to what one request moves, so ask
for part of it — `download_file()` is that loop already written. A 413 on the
**clipboard** has no such remedy: there is no `Range` on a selection, so a
clipboard past 128 KiB is out of reach rather than something to page through,
and `download_file()` is not a method it has. A 416 carries the file's real
length in `size`, which is the whole point of the status: you asked about a file
whose length you did not know, and the number comes back with the refusal
instead of behind another request. See [Files](#files).

`APIError.retry_after` carries a valid `Retry-After` header in seconds,
including on `RateLimitError` and template preparation refusals. It is `None`
when that metadata is absent or malformed; a delay alone does not make an
operation safe to retry. A `RateLimitError` the platform's edge answered before
the request reached the API (too many requests or connections from one address
or, from inside a computer, from all the computers on its host together) has no
`Retry-After`, no `RateLimit-*` headers, no JSON body and no request id, so
`retry_after` is `None`: nothing was done, and the remedy is to back off
yourself, doubling the wait between retries. Every route on this surface is
metered, including ones that go on to answer 404 — the meter runs before the
routing does — so a burst of anything counts against the same budget. The budget
is counted in cost units, not requests: a plain read costs 1, a listing or a
call into a computer (`exec()`, `screenshot()`, input) 5, a power change, a file
transfer or `account.read()` 10, a snapshot 50, and a create, clone, restore,
move, template build or agent start 100. These cost 25: `usage.read()` and
`credits.read()`, reading or exporting the audit log, creating or updating a
public URL, creating or revoking an API key, creating or updating an agent
schedule (`pause()` and `resume()` are updates), setting or clearing a
computer's snapshot schedule, and creating, updating, rotating or testing a
webhook. One API key gets half of the account's budget, and `limit` and
`remaining` are in these units.

`UnavailableError` is not only about listings. Every route on this surface ends
at a hypervisor, so any call naming a computer on a host that cannot be reached
raises it — `start()`, `exec()`, `screenshot()` — rather than a `NotFoundError`,
because the computer has not gone anywhere. Creates and resizes raise it when
the fan-out that checks your plan comes back short, and so does a host with no
room left for another guest. Retrying a read is the fix. A change answered this
way may or may not have happened, so read the current state before sending it
again (see `is_transient` below). `allow_partial=True` applies only to the
fan-out listings, which are the one case where a partial answer exists (see
[Partial listings](#partial-listings)).

These four are the edge failing rather than the platform refusing (except a 504
the platform sends itself, described next), and they are four classes rather than
one because a caller asking *did my work happen* needs four different answers.

`GatewayTimeoutError` has two sources. A 504 whose body carries the platform's
error is the platform's own deadline: a window action the computer accepted but
did not report on, or an artifact read, capture or delete, or a result capture,
that ran past its time limit. It may already have happened, so check the current
state before sending it again. A 524, or a 504 with no such body, is a proxy that
gave up before the platform answered. Then, usually, the platform has the request
and is still working on it — that is what a 524 is — so retrying the same call
unchanged can end the same way, and after one on an `exec()` the next call may
report the guest agent busy. A strong default rather than a guarantee, though: a
504 can come from a hop that never reached the platform, and a 524 can end an
upload whose body had not finished arriving. One route is the exception outright:
`agent_once()` cut off by a proxy does not carry on, because the dropped
connection stops the run, and its usage and steps are lost (see [Letting the
platform drive](#letting-the-platform-drive)). `str(e)` carries the platform's
own message where it sent one, and the SDK's explanation otherwise. See
[Long-running commands](#long-running-commands) for `start_exec()`, which holds
no request open for the length of the work.

`OriginUnreachableError` is its near-opposite: 521-523, a proxy that could not
reach the platform at all. Almost always the request was never sent, so nothing
was started — *almost*, because a connection can also time out after it was
established, and bytes already on the wire are not unsent because no answer came
back. Usually the platform restarting, and it clears on its own.

`OriginTLSError` is 525 and 526, and it is the one edge failure with no waiting
in it. An expired or mismatched certificate fails identically on every retry, so
the `wait_*` helpers raise it immediately instead of spending their timeout on
it. It is a deployment somebody has to fix.

`OriginResponseError` is 520 alone, and it is the trap in that range. Despite
the neighbouring number it does **not** mean the platform was never reached: it
means the platform *was* reached and the exchange broke on the way back. So the
work may have happened in full, in part, or not at all. Retrying a read costs
nothing; before retrying anything that *creates* something, check whether the
first attempt took effect — the alternative is two computers where you meant
one, both consuming resources, on the strength of an error that looked like nothing
happened.

The rule of thumb across all four: reads are always safe to retry, and anything
that creates deserves a look first.

`is_transient(err)` is that rule as a function, and it answers for the riskiest
caller — code wrapping an arbitrary call, possibly a `create`. It says yes to
a `ConflictError` the platform says will clear (see below), `RateLimitError`,
`UnavailableError` **on a read** and `ConnectionError` (except
`ConnectionInterruptedError`), and no to everything above whose outcome is
unknown, 502 and 504 included.

A 503 on a change is one of those. The platform documents that a change answered
503 may or may not have happened — a failure after the request was sent is
answered the same way — so `is_transient()` answers `False` for an
`UnavailableError` whose request was not a `GET` or `HEAD`, and every error
carries the request's `method` so you can see which it was. Read the current
state before sending a create, a command, a delete or a secret change again.
The SDK's own `retries` never replays a change either.

The one 503 on a change that answers `True` says so in its body: a call that
starts an agent run, refused with `reason == "draining"` while the platform is
about to restart for an update. That refusal comes before anything starts, so
nothing ran and nothing was charged; send the same call again after
`retry_after` (or let `retries` do it — see
[Letting the platform drive](#letting-the-platform-drive)). Only the word at the
top of the body counts, and not on an error carrying a run in `e.agent` or a
body that accounts for one (`usage`, `steps`, `steps_taken`, `cost_usd`,
`thread_id`), nor on an answer reached through a redirect, which answers
another request than the one sent.

The `wait_*` helpers do not ask it. They replay idempotent reads under a
deadline you set, so they ride out every 5xx — a hypervisor briefly away during
a boot is what a poll loop is *for* — and give up only on a failure describing
the **request**: a 4xx other than 408, 409 and 429, a 3xx, a certificate, or a
524. Two audiences, two answers.

One caveat the table cannot show: these classes are for failures that arrive as
an HTTP status. The agent loop reports its own failures as events inside a
successful response, and a gateway or origin status relayed that way comes back
as a plain `APIError` — the stream having been delivered is proof no proxy
abandoned anything. So `except GatewayTimeoutError` around `agent()` will not
catch a 504 the platform is *reporting*; catch `APIError` and read `.status`.

`ConflictError` is the one worth catching separately, and **whether retrying
helps is in the body, not the status**. Many clear by themselves: something is
in flight that the operation cannot run alongside — a disk still being copied,
a snapshot being taken, a delete already under way, a guest agent that has not
finished coming up, or a suspend committed to the computer a moment before your
call. Others describe a decision about the request, and no amount of waiting
changes them. Template preparation is an exception of its own: inspect its
state and error, then deliberately continue with the returned token and the
original create arguments when appropriate, as shown above.

Read `APIError.reason`, one word the platform puts beside the sentence:
`contention` (something in flight) and `starting` (the guest agent's boot
window, two minutes after a start, a restart or a reboot inside the guest)
make `is_transient()` answer `True`, and so does `draining` on a 503 (a call
that starts an agent run, refused during a platform update before anything
started, as above), except on an agent run that had already taken a step;
`unavailable` (the computer is not
running — start it), `running` (the computer IS running and the request needs
it stopped, such as a resize — stop it; waiting never helps), `unsupported`,
`exists`, `revoked`, `name_taken` (a secret name the account already uses —
pick another), `stale_revision` (a secret write naming a `revision_id` that
has moved — read it again) and `unsupported_on_macos` (a macOS computer cannot
have this, such as SSH, a rename or a resize) make it answer `False`. The set is
open: an absent or unknown word is treated as unclassified, and an unclassified
`ConflictError` answers `False`, because the platform says absent means no
classification and that treating every 409 as transient loops forever. The
exceptions are two `code`s documented as passing, which answer `True` on a body
with no `reason`: `idempotency_in_progress` (the keyed call is still running;
send it again with the same key for its answer) and `WORKSPACE_MOVING` (the
computer is being moved to another workspace; a `WORKSPACE_MOVING` that says
`reason: "unsupported"` is a change that needs the dashboard, and stays
`False`). Until 0.13.0 an unclassified 409 answered `True`.

So these never answer `True`, whatever the loop: a public URL's `LABEL_TAKEN`
or `PUBLIC_URL_LIMIT`, a webhook past the account's subscription cap or a test
of a disabled one, an SSH key already registered or past the key limit, a
seventeenth background command on one computer, `MoveRequiredError`,
`FileExistsError`, `CreateOnlyConflictError`, `ComputerNotRunningError` and
`template_image_preparing`. A 409 that clears by waiting carries `reason`
`contention` or `starting` (a disk still being copied, another computer's move
running on the account), and `is_transient` already answers `True` for it.
Apart from the two passing `code`s above, a 409 with no `reason` is normally not
one that waiting fixes: read the message for the step it names rather than
retrying. Three can still end without a change from you, and `is_transient`
answers `False` for them because a retry loop is not the answer:
`TRIAL_CREATE_PENDING` (wait for that computer, and never create again);
`store_not_encrypted` (try a create once or twice, a clone later; see the code
table above for both); and a macOS create whose message begins
`The Mac assigned to this account`, which has no `code` either. Nothing was
created. If that Mac is halted, draining or not answering, a create sent later
can succeed once it is back in service, but not one sent again at once. If it is
no longer registered, or is not registered as a Mac, contact support.

A retry loop on it terminates because it has a deadline, not because of any
status: a guest agent that stays silent past its boot window does stop being a
conflict and become a 502, but `wait_for_guest` polls through a 502 as well —
an agent that is merely slow answers one for its first seconds too.

```python
import mandala_computer as mc

try:
    c.snapshot()
except mc.ConflictError:
    c.wait_until_built()  # or just try again shortly
    c.snapshot()
```

## The `mandala-py` CLI

Your own terminal against a computer, addressed by name or id. A value shaped
like a computer id (`vm-` and twelve lowercase hex digits) is always that id:
one the listing does not hold is read from its own route, and a 404 there is
the answer, never a computer named after it. Authentication is the SDK's:
`MANDALA_API_KEY` in the environment.

`mandala-py` is the Python package's command. The npm package
(`npm install -g mandala-computer`) installs `mandala`, which does what the
commands below do (`move` and the proxy commands sit under `computers` there).
It adds `login`, the computer lifecycle, `exec`, files,
screenshots, snapshots, templates, usage and agent runs; reach for it where
Node is available. Through 0.5.0 both packages installed `mandala`, and
whichever came first on PATH won.

Some of the API has a command in neither CLI, and is in the SDK (and the MCP
server) only: [desktop input](#driving-the-desktop), [windows](#what-is-on-the-desktop)
and [the clipboard](#the-clipboard); [execution records](#stable-execution-reads),
[retained output and results](#retained-results-and-artifacts),
[activities and signals](#activity-and-signals); and the computer
[event stream](#events). Background commands, deleting a computer with its
snapshots, snapshot holdings, the usage window, waiting for a computer and
[public URLs](#public-urls) and the [credential gateway](#credential-gateway) have
`mandala` commands but no `mandala-py` one; see
[Relationship to the other clients](#relationship-to-the-other-clients).

```sh
mandala-py terminal dev               # an interactive shell in the guest
mandala-py ssh --setup dev            # once: register your key, switch SSH on
mandala-py ssh dev                    # real OpenSSH, through the platform's gateway
mandala-py scp .env dev:/home/user/app/.env
mandala-py scp dev:/home/user/report.csv .
mandala-py webhooks list              # and create, get, update, delete, rotate, test, deliveries
mandala-py secrets list               # names and revisions, never values; get NAME for one
mandala-py whoami                     # person, account, role, workspace, key
mandala-py closure get                # whether the account is scheduled to be closed; and cancel
mandala-py api-keys list              # and create, revoke; key must be allowed to manage keys
mandala-py workspaces list            # and get, members (a name or id), create, rename, rm --yes
mandala-py workspaces use research    # a default workspace for this profile; current, use --clear
mandala-py operations list            # and get ID, wait ID; --computer takes a name or id
mandala-py agent schedules list       # and create, get, update, pause, resume, delete --yes
mandala-py guest-token dev off        # or on; omit to show whether guest tokens may be fetched
mandala-py move dev --ram-mb 65536 --wait   # after a resize answered move_required
mandala-py move dev --workspace wsp-0123456789ab  # change its workspace
mandala-py move dev --workspace unassigned      # explicitly leave its workspace
mandala-py moves list                 # running, or finished in the last day; --computer
mandala-py browser-proxy set dev http://proxy.example.com:3128 --bypass '<local>' --wait
mandala-py browser-proxy get dev      # and clear
mandala-py egress-proxy set dev https://proxy.example.com:3128 --credentials csec-0123456789abcdef
mandala-py egress-proxy get dev       # and clear; set keeps the credentials for an unchanged server
mandala-py logout                     # forget the saved profile; the key stays valid
mandala-py --version
```

With `--json`, a command's result is printed as the API's own record, in its
snake_case. Every command accepts `--json` except `terminal` and a plain `ssh`
(not `ssh --setup`), which refuse it with `unsupported_mode`. A delete prints
`{"id", "deleted": true}` (`secrets rm` adds the `name` unless it looks like a
value; `ssh-key rm` prints `"removed": true`), and `scp` prints `{"source",
"destination", "bytes", "confirmed"}` — on an upload `bytes` is what was sent
and `confirmed` says whether the platform reported what it wrote; a reported
count that differs from what was sent is refused (`invalid_arguments`, in both
modes), as `mandala` refuses it.
`browser-proxy` and `egress-proxy` `set` and `clear` print the computer's record
without its `vnc` desktop URLs, as `mandala` does; their `get` prints the
setting alone, with the computer's `id` and `name`. A failure prints nothing on
stdout: it writes its `error` object as one JSON line on stderr and exits 1,
or 2 for a usage error — a command line the parser refuses: an unknown command
or option, a missing or extra argument, or an option value of the wrong type or
outside its listed choices — and for `ssh --json`, as `mandala` does. `code` is
one snake_case word naming the kind of failure, the same word
the npm `mandala` CLI reports — `not_found`, `unauthenticated`,
`permission_denied`, `conflict`, `rate_limited`, `unavailable`,
`invalid_arguments`, `ambiguous_computer`, `unsupported_mode`,
`missing_credentials` (and the other local credential stages), `exists`,
`timeout`, `io_error` (with `details.errno`) and the rest listed in that
package's README — never a class name. `status`, the platform's `reason` word
and the platform's own `code` (as `api_code`, such as `LABEL_TAKEN` or
`PUBLIC_URL_LIMIT`, which are both a `conflict`) ride beside it when there are
any, and so do `retry_after_ms` (the platform's `Retry-After`, in milliseconds)
and the `request_id`, `idempotency_key` and `operation_id` a failure
carries. Without `--json`, a refusal from the platform ends its line with the
same two facts: `mandala-py: The label "demo" is taken; choose another. (HTTP
409, LABEL_TAKEN)`, or `(HTTP 404)` when the platform sent no code, followed by
`mandala-py: the platform asked to wait 30s before trying again` when it sent a
`Retry-After`. A mistyped command prints its whole help, not one line.

Every command whose call is keyed takes `--idempotency-key KEY` (1 to 255
printable ASCII characters, no space) and sends it instead of a key of its own:
`move --ram-mb`, `browser-proxy set` and `clear`, and `egress-proxy set` and `clear`. So
a command whose answer was lost, and whose error named a key, can be sent again
with that key: the platform does not carry one key out twice. Without
`--json`, such a failure ends with a line naming the key (and the request id),
and, when it names no operation, the two ways on: `(find its operation with:
mandala-py operations list --idempotency-key KEY; or send the same command
again with --idempotency-key KEY, which the platform does not carry out
twice)`. A key of your own is shell-quoted in both commands, and one starting
with `-` is written `--idempotency-key=KEY`, so they paste back into a shell as
they read. With `--json` they are the error's `idempotency_key` and `request_id`.
A key the platform would refuse is refused before any request
(`invalid_arguments`). `operations list --idempotency-key` stays a filter.

```sh
mandala-py move dev --ram-mb 65536 --idempotency-key 3f2a9c        # the key the failure named
```

`move COMPUTER --workspace ID|unassigned` changes the workspace and prints the
updated computer with `--json`, excluding `vnc` desktop credentials. The ID must
be `wsp-` followed by twelve lowercase hexadecimal digits; `unassigned` sends an
explicit null destination. This mode needs a member or owner's account-wide
credential and the same stopped/no-saved-session/no-snapshots/no-bindings
conditions as `move_to_workspace()` above. It performs no cleanup and never uses
the saved workspace default. It cannot be combined with `--ram-mb`, `--cpu`,
`--disk-gb`, `--wait`, `--timeout-ms`, `--poll-ms` or `--idempotency-key`; mixed
options are refused before any request. `move --ram-mb` retains its host relocation
and wait behavior, and `moves list` lists host moves.

`terminal` opens the platform's terminal websocket: a PTY the platform keeps
alive server-side, running as the desktop user. Disconnecting *detaches* rather
than ends it — the shell and whatever it was running keep going, and running the
same command reattaches with the last 128 KiB of its output replayed. A terminal
that stops reading its output (a paused pipe, a stopped job) is disconnected once
it is about 4 MiB behind or has not taken any for 15 seconds, and the command
exits 255. The shell keeps running, but older output is lost, so write output you
must keep to a file. `--session <name>` keeps several; the shell's exit code
becomes the command's own. Inside, plain `nano`/`vim`/`echo` work as they would
over real ssh.

Where the shell's status cannot be had — the link dropped before the exit frame
arrived, or the frame carried no readable code — `terminal` exits **255** and says
why on stderr, the same status ssh itself uses for that. It never exits 0 for a
status it did not read, so a wrapper that gates on it — `mandala-py terminal dev <
build.sh && ./deploy.sh` — will not ship on a build whose end nobody saw. Pipe
a script in and it must end with `exit`: the guest shell is on a PTY the
platform keeps alive, so it never sees the EOF that ends `ssh host < script`
against a real host, and without it the shell returns to its prompt and sends
no exit frame at all. A detach is one of those cases: the
session survives and reattaching still works, but the command's fate is
unknown until you do. When another connection takes the session, or the platform
refuses or closes it, the line on stderr says so. If it says input was rejected,
input accepted before that may still run: reattach and check the shell before
sending anything again.

The interactive `terminal` command currently requires a Unix-like local terminal.
`scp` remains available on Windows, including with drive-letter paths.

`scp` copies one file per invocation, the side spelled `<computer>:/path` being
the guest. It rides the files API rather than the terminal, so it works
without any shell in the guest at all. A download is paged, so a file larger
than the 64 MiB one request moves copies like any other, and a copy that is
refused leaves the local file alone. An upload up to 64 MiB is one request; a
larger one, up to 2 GiB and to a Linux guest only, goes up through the resumable
upload in 4 MiB chunks, as `mandala scp` does, and its upload receipt is removed
once the file is in place (`--json` names it as `cleanup_upload_id` if that
removal failed). An interrupted one names its upload id: send the same `scp`
again with `--upload-id ID` and the unchanged file to carry on from what the
guest holds. A file over 2 GiB is refused before it is read.
`--no-overwrite` makes an upload create-only: a guest path that is already
taken is refused, and that upload writes nothing. It is refused on a download. A
macOS computer refuses `scp` in both directions (`unsupported_on_macos`): it has
no file transfer.

A few answers worth recognizing. A suspended computer is not resumed by
`terminal`, unlike the rest of the API: it is refused, and the fix is to start
it, then retry. A computer that predates the terminal feature answers 409 until
it is stopped and started again (a restart is not enough, deliberately — a
resumed session must match its saved device topology). A `503` with
`reason: "contention"` means another terminal on the computer is part way
through its first-time setup; `terminal` opens it again a few times before
giving up. Any other refusal prints the platform's sentence with its status and
code, as every other command does. Windows guests have no terminal yet.

`webhooks` is the CRUD from the section above, and only that — the CLI does not
receive webhooks; a receiver is a server, and `verify` is what it calls.
`create` and `rotate` print the subscription as JSON with its secret, once, and
say so on stderr. `list` and `deliveries` print a table, or the rows as JSON
with `--json`. On `update`, `--event`/`--computer` repeat to replace a filter
and `--all-events`/`--all-computers` clear one; `--enable`/`--disable` switch
deliveries.

```sh
mandala-py webhooks create https://ci.example.com/mandala --event process.exited
mandala-py webhooks update whk-2b7d4c809f3c1a7e --all-events --enable
mandala-py webhooks test whk-2b7d4c809f3c1a7e && mandala-py webhooks deliveries whk-2b7d4c809f3c1a7e
```

`secrets` manages the account's [secret store](#secrets). `set NAME` creates the
secret or replaces its value, and reads the value from stdin — dropping one
trailing newline (`\n` or `\r\n`, never a lone `\r`), which `--keep-newline` keeps — or, at a terminal, from a prompt
that does not echo. Never from the command line, where it would land in shell
history and in every process listing. A NAME that looks like a secret's value
rather than a name — `secrets set "$GITHUB_TOKEN"`, a token typed where the
name goes — is refused with `invalid_arguments` before the value is read, with
nothing sent and without repeating it; `--no-value-check` sends a real name the
check misreads as typed. `list` prints each secret's id, name, scope, revision
and dates. `rm NAME` deletes by name or id at the revision it read, reading it
again if somebody changed it in between (up to three attempts), and never
repeats an operand that looks like a value. `get NAME` prints one secret's id, name, scope, revision and dates,
found by name or id as `rm` finds it (`--json` for the platform's record).
`--workspace ID` names a workspace's scope on all four; without it they work
on the account-wide secrets. No command prints a value, because the platform
returns none.

```sh
printf %s "$OPENAI_API_KEY" | mandala-py secrets set OPENAI_API_KEY
mandala-py secrets set KUBECONFIG --keep-newline < ~/.kube/config
mandala-py secrets get OPENAI_API_KEY
mandala-py secrets rm OPENAI_API_KEY
```

`whoami` prints who the credential is. `api-keys list | create | revoke` manage
the holder's keys and need the calling key to be allowed to manage keys, which
only a dashboard session turns on (Settings → Credentials → API keys → the key's
menu → **Allow managing keys**); without it the platform's own sentence is
printed, which says where to allow it (`--json`: `code` `permission_denied`,
`status` 403). `create` prints only the new key on stdout, so
`KEY=$(mandala-py api-keys create --name ci)` captures it, and says what it made
on stderr; `--json` prints the platform's object with the key under `raw`. It is
shown once. `revoke` names on stderr the webhooks made through the key that
still deliver and the public URLs still open; `--json` carries both lists.

`workspaces list` prints the workspaces the key reaches, with the ids that
`secrets --workspace` and `api-keys create --workspace` take; `workspaces get
WORKSPACE` prints one, by name or id, and one the key cannot see is
`not_found`. `workspaces members WORKSPACE` lists the account's accepted members
with their roles, `SUSPENDED` for global sign-in suspension, and `WAITING FOR
SEAT` for members awaiting a plan seat. The two states are independent. The
seat column prints `yes`, `no`, or `-` when an older server leaves it unknown;
the roster does not guarantee access. Listing members needs an account-wide
key: a key confined to a workspace gets the platform's 403 (`--json`: `code`
`permission_denied`). Each takes `--json` for the unchanged platform rows.

`get` and `members` resolve a name as `rename` and `rm` do: a value shaped
like a workspace id is sent as that id, a name that fits exactly one workspace
this key can reach becomes its id, and a name that fits more than one is
refused (`ambiguous_workspace`) with their ids.

`workspaces create NAME`, `workspaces rename WORKSPACE NEW_NAME` and
`workspaces rm WORKSPACE --yes` need an owner's account-wide key; `rename` and
`rm` take a name or an id. `rm` does nothing without `--yes`
(`confirmation_required`), because deleting a workspace revokes every API key
confined to it; it prints how many. A workspace that still holds computers or
active secrets cannot be deleted: the platform refuses it (`conflict`, 409)
saying how many, and nothing is deleted or revoked. Move its computers with
`move COMPUTER --workspace ID|unassigned` or delete them, and explicitly delete its active
secrets first. A secret refusal preserves `reason: "unsupported"` in `--json`
output and is not retried automatically.
Deleted secrets do not block workspace deletion; one that a computer,
credential gateway or egress proxy still uses keeps counting toward the
account's limit of 1000 secrets until nothing uses it, and one nothing uses
frees its place at once.
`rm` also deletes the webhook subscriptions confined to the workspace, with
every delivery record they hold (pending ones included); the answer does not
count them, and account-wide subscriptions are untouched. If they need to be
kept or recreated, list them first with `webhooks list` using a key scoped to
that workspace.

`workspaces use WORKSPACE [--profile NAME]` saves a default workspace, by name
or id, for a saved profile (`--profile`, else `MANDALA_PROFILE`, else the
default). `secrets list`, `set` and `rm`, and `api-keys create`, then use it
whenever `--workspace` is not given, and say so in one stderr line; an explicit
`--workspace` always wins, and `workspaces use --clear` is the way back to
account-wide (there is no per-command override). The workspace is resolved
through the API as `rename` resolves it; no key is minted, and the profile's
key and scope are unchanged. `workspaces current` says which workspace applies
and why; with `--json`, `{"profile", "workspace": {"id", "name"} | null,
"source"}`, where `source` is `key` (the key is confined to it), `profile` (the
saved default) or `none` (account-wide). It needs no network.

The default lives in `~/.mandala/defaults.json` (mode 0600, written under its
own `.defaults.lock` with the same checks as `credentials.json`), keyed by
profile and by the account the profile was logged in to: after a login to
another account it is ignored, and `workspaces current` says so. The npm
`mandala` CLI reads and writes the same file. `credentials.json` is never
changed, so an older SDK or CLI reading it is unaffected. A `defaults.json`
that cannot be read (not valid JSON, another version, or readable by others)
is ignored with a note by `secrets list`, which only reads. `secrets set`,
`secrets rm` and `api-keys create` refuse instead, sending nothing, rather than
act account-wide: pass `--workspace`, or fix or delete the file. It is never
overwritten: `workspaces use` asks you to delete or fix it. `logout` removes
the profile's default as well.

A profile whose key is confined to a workspace already has that one:
`workspaces use` of another is refused (log in again without `--workspace` for
an account-wide key), and of its own saves nothing. With `MANDALA_API_KEY` set
there is no profile to save a default in, so `workspaces use` is refused and no
default applies.

`move COMPUTER --ram-mb N [--cpu N] [--disk-gb N]` is the step the platform
offers when a resize is refused with `move_required` (`MoveRequiredError`,
with `move_possible` true): it copies the stopped computer to another host in
its region and applies the new size there. `--ram-mb` is required, as the size
that did not fit; the others are left alone unless given. It prints the move
as it was accepted (state, whether it is live, the target size, when it
started). `--wait` waits for it to finish (`--timeout-ms`, 15 minutes unless
set, and `--poll-ms`) and exits 0 only when its state is `done`; `moved` (on
the new host at its OLD size: resize it again there), `failed` (nothing
changed) and `lost` (read the computer) exit 1 with a note on stderr. One move
runs per account at a time. `moves list` prints the moves still running and
those finished in the last day, one row per computer; `--computer` keeps one
computer's, by name or id. A value shaped like a computer id (`vm-` and twelve
lowercase hex digits) is that id, never matched against names, here and on
`operations list --computer`, so a deleted computer's rows are found by its id.
Both take `--json` for the platform's records.
`move` is a top-level verb, as `terminal` and `scp` are, since this CLI has no
`computers` group.

`closure get` reads `client.account.closure()` and prints where the account's
closure stands: `none`, or `scheduled` with when it was asked for, by whom,
when the account will be deleted and how to cancel, or `in progress` once the
deletion has started. `closure cancel` calls `client.account.cancel_closure()`
and says what it did: the account is kept, nothing in it was deleted, and what
became of the subscription's renewal (back on, being turned back on, ended, or
unchanged). Both need an owner's account-wide key and take `--json`; the
cancel's record includes `renewal`. No command asks for a closure: an owner
does that in the dashboard. A refusal carries the platform's code:
`ACCOUNT_CLOSURE_NOT_REQUESTED` when there is nothing to cancel,
`ACCOUNT_CLOSURE_IN_PROGRESS` when the deletion has started and can no longer
be cancelled, `ACCOUNT_CLOSURE_DISABLED` where closing an account from the
dashboard is not offered. A 503 on the cancel means it was not recorded and
the closure is still scheduled: run it again.

`logout [--profile NAME]` forgets one profile that `mandala login` saved in
`~/.mandala/credentials.json` — the one `--profile` or `MANDALA_PROFILE` names,
else the default — under the same lock the npm CLI's login takes. **The key it
held stays valid** until it is revoked, and logout prints its id for that.
Removing the default while other profiles remain makes the first of them by name
the default, and says so; removing the last removes the file. With no profile
saved at all it says `Not logged in; nothing to remove.` and exits 0. A profile
that is not saved while others are is an error (`not_logged_in`) and nothing is
written. An API key in `MANDALA_API_KEY` is untouched and still authenticates
every command.

### SSH access

`mandala-py ssh` is real OpenSSH: your own `ssh` binary, your own key, port
forwarding, `scp` and `sftp`. Connections go through the platform's SSH gateway
(`ssh.mandala.computer`, port 2222), a jump host that checks your key; the
computer's own sshd then logs you in as `user`.

Once per computer, register a public key and switch SSH on:

```sh
mandala-py ssh --setup dev            # uses ~/.ssh/id_ed25519.pub, id_ecdsa.pub or id_rsa.pub
mandala-py ssh --setup dev --key ~/.ssh/work.pub
```

`--setup` proves the key is yours (see below) by signing a challenge with
`ssh-keygen -Y sign`: through ssh-agent, or with the private key beside the
`.pub`, which may ask for its passphrase. When it cannot sign (no `ssh-keygen`
on PATH, the key in neither place, a platform that issues no challenges), it
registers the key `unproven` and says why on stderr; `mandala-py ssh` connects
by the computer's id, so that still works. `--no-proof` skips the signing.

`--setup` is safe to repeat: a key whose fingerprint is already registered is
left as it is, unsigned and not uploaded again. `mandala-py ssh-key add` proves
an `unproven` one this account's API key added, which binds it to the API key
it runs with; an unproven key that reaches other accounts is proven by removing
it and adding it again from the dashboard. It stops instead (`ssh_key_elsewhere`, exit 1, SSH left as
it was) when that key is bound to another of your accounts, because this
account's computers would refuse it: remove it and add it again from the
dashboard to use it on every account, or pass `--key` with a separate key. Then
connect. Everything after the computer goes to `ssh`
unchanged, and `mandala-py ssh` exits with `ssh`'s own status:

```sh
mandala-py ssh dev
mandala-py ssh dev -- uname -a
mandala-py ssh dev -L 8080:localhost:8080     # the guest's port 8080 on yours
mandala-py ssh dev -i ~/.ssh/work             # the key is offered to the gateway too
```

The CLI fills in the jump and pins the gateway's host key, in a known_hosts
file it keeps at `~/.mandala/ssh_known_hosts`. Each computer's own host key is
trusted the first time you connect and stored in the same file under the
computer's id, so renaming the computer does not look like a new machine.

`mandala-py ssh` never falls back to `mandala-py terminal`. If SSH is off for the
computer, you have no key registered, the computer was made from a template
that predates SSH (create a new computer) or runs macOS, which does not support
SSH, or there is no `ssh` on your PATH (exit 127), it exits non-zero with one line saying what to do.

The pieces, one at a time:

```sh
mandala-py ssh-key list               # --json for the rows
mandala-py ssh-key add [PATH] [--name NAME]   # signs a challenge with ssh-keygen
mandala-py ssh-key add [PATH] --no-proof      # unproven: reaches computers by id only
mandala-py ssh-key challenge          # a challenge to sign yourself, to prove the key is yours
mandala-py ssh-key add [PATH] --challenge sshkc-… --signature-file sig.txt
mandala-py ssh-key rm sshk-74025eba1b658b99
mandala-py ssh-access dev             # the status; --json for the object
mandala-py ssh-access dev on          # or off
```

A key belongs to you rather than to an account. One added from the dashboard
reaches the computers of every account you are an owner or member of; one added
with an API key (the CLI and this SDK) reaches only the account that key acts
on, and is removed when the key is revoked. Each person holds eight. The listing
shows every key you hold, whichever account asks; each key's `reach` says where
it works from there: `everywhere`, `this_account` or `another_account` (which
account is not said). A key is registered once, so a key bound to another
account cannot be added again here. An API key removes only a key whose reach is
`this_account`: `mandala-py ssh-key rm` on any other key, one added from the
dashboard (or with an API key before keys were bound to an account) or one bound
to another account, fails as if the id were unknown. Remove those from the
dashboard.

**Prove the key is yours to reach a computer by its name.** A public key is
public, so a key added from its `.pub` line alone is `unproven`
(`SshKey.possession`): it connects to a computer named by its id, and one named
by its name is refused. To add it `proven`, sign a challenge with its private
half:

```python
import subprocess
from pathlib import Path

home = Path.home() / ".ssh"
issued = client.ssh_keys.challenge()
signed = subprocess.run(
    ["ssh-keygen", "-Y", "sign", "-n", issued.namespace, "-f", str(home / "id_ed25519")],
    input=issued.challenge,
    capture_output=True,
    text=True,
    check=True,
)
key = client.ssh_keys.add(
    (home / "id_ed25519.pub").read_text(),
    challenge=issued.challenge,
    signature=signed.stdout,
)
assert key.possession == "proven"
```

`issued.sign_command` is that command, naming `~/.ssh/id_ed25519`. A challenge
is yours alone, works once and expires within minutes. Adding an `unproven` or
`legacy` key again with a signature replaces it and makes it `proven`; a
`legacy` key (added before proof was asked for) connects by id or name as it
always did. Pass both `challenge` and `signature`, or neither.

#### Without the CLI: `ssh-config`, VS Code, scp and sftp

`mandala-py ssh-config dev` prints a `~/.ssh/config` entry: a `Host` block for the
gateway, with its pinned key, and a `Host dev` block that jumps through it.
`--write` adds it to `~/.ssh/config` between marker comments, replacing the
block it wrote before for that computer and leaving everything else alone (a
missing file is created with mode 0600). After that, every OpenSSH tool knows
the computer by name:

```sh
mandala-py ssh-config dev --write
ssh dev
scp report.csv dev:/home/user/
sftp dev
```

The block is written under the computer's id instead of its name when the name
cannot be a `Host` (it holds a space or a `*`, say). It is too, with a note on
stderr saying why, when another computer has the same name, when the list of
your computers could not be read in full to check that, or when ssh would also
read the name as another destination: a hostname such as `github.com` or
`corp.internal`, an IP address in any form a resolver reads (`10.5` is
`10.0.0.5`, and macOS reads `08.0.0.1` as `8.0.0.1`), a bare number,
`localhost`, the gateway's `mandala-gateway`, or another computer's id,
compared without regard to case. A block under such a name would take over
every connection you make there. The id is used as well when a block already
in `~/.ssh/config` uses the name for another computer, as its `Host` or as its
id: one written with another account's API key, say, which the list of your
computers does not show. Your computer's own earlier block never counts, and
`--write` replaces it. Connect with `ssh <id>` then (`--json`'s `host` says
which); a dotted name such as `ubuntu-24.04` is kept. If another computer's
block in `~/.ssh/config` already has the id itself as its `Host` (a computer
named after this one's id, say), there is nothing left to fall back to:
`ssh-config` refuses with a `conflict` error naming that computer, and prints
and writes nothing. Remove that block, then run it again. A block you edited
by hand counts under every alias of every `Host` line in it, read as OpenSSH
reads them (`Host dev other # mine` holds both `dev` and `other`); a negated
`!pattern` does not count, and a wildcard is compared as written.

One case has a way out instead: two computers each named after the other's id
(`vm-1` named `vm-other`, and `vm-other`, in another account, named `vm-1`).
Whichever is written second would refuse, and removing the other block only
moves the refusal to that computer, so the one arrangement that lasts is both
under their ids. `--write` makes it in one go: it writes this computer under
its id and changes the other block's `Host` line, and nothing else in it, to
that computer's id, with a note on stderr. Printing or `--json` without
`--write` refuses and says so. When the other block has more than the one
alias the CLI writes, or its id is another block's `Host`, it is refused as
above. In this case, when `~/.ssh/config` also holds a byte that is not valid
in the system's text encoding, `--write` cannot rewrite the file, so every mode
refuses and says to fix that byte first.

Apart from that one case, `--write` replaces only the block of the computer it
is run for, so a block an earlier version of the CLI wrote under such a name
stays in `~/.ssh/config` until you run
`mandala-py ssh-config <computer> --write` again for that computer. To find one, read the `Host` line after each
`# >>> mandala computer <id> >>>` marker in `~/.ssh/config`, and run `--write`
again for any whose `Host` is a hostname, an IP address, a bare number,
`localhost`, `mandala-gateway`, another computer's id, or a name another
computer, or another block's `Host`, also has. For a computer that no longer
exists, delete its block, markers included. `--write` also removes any later
copy of the block of the computer it is run for, or of the gateway's block (an
earlier `mandala` CLI could append one to a `~/.ssh/config` saved with CRLF
line endings), unless a line of your own follows that copy before the next
`Host` or `Match` line, or a later copy whose `# <<< mandala … <<<` line was
deleted, which is left in place with every copy after it.

In VS Code, with the Remote-SSH extension, run **Remote-SSH: Connect to
Host…** and pick `dev` — it reads the same file. **Add New SSH Host** also
takes the one-liner below, but the entry it writes carries no pinned gateway
key, so prefer the `--write` entry.

Without the CLI at all, this works once `ssh-access` is on and your key is
registered (you will be asked to confirm the gateway's key the first time):

```sh
ssh -J mandala@ssh.mandala.computer:2222 user@dev
```

The gateway's host key fingerprint is
`SHA256:09QlEDFrF+XXV/2u4X/pBAufS+8iaKwRzW6+EvIPVkg`.

#### `terminal` or `ssh`?

`mandala-py terminal` needs no key and no SSH setting: it is a shell over the
platform's own websocket, on a PTY the platform keeps alive, so a disconnect
detaches rather than ends it. `mandala-py ssh` is OpenSSH end to end, so it has
forwarding, `scp`, `sftp`, agent forwarding and every editor that speaks SSH,
and a session ends when the connection does.

#### Self-hosting and testing

Two environment variables point the CLI at another gateway:
`MANDALA_SSH_GATEWAY=host:port` (port 2222 if omitted) and
`MANDALA_SSH_GATEWAY_KNOWN_HOSTS`, a known_hosts line — or the path of a file of
them — pinning that gateway's key. With only the first set, the public
gateway's key is pinned under the new address, for the same gateway reached
another way.

In the SDK the same operations are `client.ssh_keys.list()`,
`client.ssh_keys.add(public_key, name=None)`, `client.ssh_keys.remove(key_id)`,
whose `SshKey` carries `reach` (`None` from a platform that does not report
it; `remove()` raises `NotFoundError` for any key whose reach is not
`this_account`, as for an unknown id), and on a computer `c.ssh_access()` and `c.set_ssh_access(enabled)`, which answer
an `SshAccess` (`enabled`, `available`, `pending`, `key_count`, `keys_pushed`,
`error`). The async client has the same methods.

### Guest identity tokens

A program on a computer can fetch a short-lived token that calls this API as
that computer (at no more than the member role, for one hour), instead of
keeping an API key on its disk. Whether it may is a per-computer setting, on by
default: `c.guest_token_setting()` reads it as a `GuestTokenSetting`
(`enabled`, `active_tokens`, `token_url`), and `c.set_guest_token_enabled(False)`
(owners only) turns it off and revokes every token the computer holds at once,
answering a `GuestTokenSettingChange` whose `revoked` says how many. The async
client has the same methods. From a shell, `mandala-py guest-token dev` shows
the setting and `mandala-py guest-token dev off` (or `on`) switches it.

A guest token may not run a command (`exec`), send input, or write a file or an
upload to the computer, nor open a browser connection or change the computer's
SSH setting: those calls raise `PermissionDeniedError` (403), so use an API key
for them.

A token ends:

- when it expires, after one hour, or when the setting is turned off;
- when an API key or connected app that could reach the computer is revoked, or
  the key expires;
- when an SSH key that could log in to the computer is removed;
- when anyone on the account is removed, suspended, has their role changed, or is
  held by the account's required two-factor authentication;
- when a leaked credential is revoked with rotation (none is issued until that
  has run);
- when support access opens, or a control share of the computer is made (none is
  issued while either lasts, or for ten minutes after);
- when the computer is deleted, lost or moved to another workspace;
- when 16 newer tokens have been issued to the same computer, which keeps at most
  16 unexpired ones.

After a key, connected app, SSH key or member change, no new token is issued for
ten minutes.

A token that has ended raises `AuthenticationError` (401, `reason` `"revoked"`).
Fetch a new one with both `Mandala-Metadata: true` and
`Mandala-Metadata-Refresh: true`: without the second header the same dead token
may be answered for a few minutes. Refresh only after a 401, since each refresh
counts toward the 16. While no token may be issued the token address answers 403
with no `reason` (`"disabled"` means the setting is off): wait and try again,
for up to about ten minutes after a key or member change.

Guest tokens do not work on macOS computers: nothing answers `token_url` there
and a connection to it times out. The setting still reads `enabled=True` by
default and can be switched, but has no effect. Use an API key limited to that
computer (`computer_ids`) instead.

A computer may hold at most 32 connections open to the API and open 10 new ones a
second (bursts of up to 50), and connections to public URLs count toward both. One
past either limit is dropped, so it fails as a connect timeout rather than a
`RateLimitError`. `httpx` allows 100 by default, so a program making many calls at
once there should cap its pool. Set the timeout too, because a client of your own
brings its own:

```python
import httpx
from mandala_computer import AsyncClient

limits = httpx.Limits(max_connections=32)
client = AsyncClient(http_client=httpx.AsyncClient(timeout=60, limits=limits))
```

## Relationship to the other clients

| | |
|---|---|
| [TypeScript SDK](https://github.com/mandalacomputer/typescript-sdk) | `npm install mandala-computer`, with the `mandala` CLI |
| [MCP server](https://github.com/mandalacomputer/mcp) | `mandala-computer-mcp`, for Claude Code / Claude Desktop |

All three bind to the same `/api/v1`.

### The same operation under each client's name

The clients follow their own language's naming, so one operation can go by
several names. Where a client has no way to do it, the cell says so with —.

| Operation | TypeScript SDK | Python SDK | MCP tool | `mandala` CLI | `mandala-py` CLI |
|---|---|---|---|---|---|
| A command in the background | `execBackground()`, then `execPoll(pid)` and `execKill(pid)` | `start_exec()`, then `background_command(pid).poll()` and `.kill()` | `exec` with `background: true`, then `exec_poll` and `exec_kill` | `computers exec --background`, then `computers exec-poll` and `computers exec-kill` | — |
| Delete a computer with its snapshots | `delete({ deleteSnapshots: true, expect })` | `delete(delete_snapshots=True, expect=…)`; `purge_snapshots` is the deprecated name | `delete_computer` with `delete_snapshots` and `expect` | `computers delete --delete-snapshots --expect` | — |
| Snapshot holdings (count, bytes, fingerprint) | `holdings()`, or its alias `snapshotHoldings()` | `snapshot_holdings()` | `snapshot_holdings` | `snapshots holdings` | — |
| The usage window | `usage.read({ from, to })` | `usage.read(since=…, until=…)`, or `from_=` and `to=` | `get_usage` with `from` and `to` | `usage --from … --to …` | — |
| Change a computer (`PATCH`) | `update({ … })` | `rename()`, `resize()`, `set_idle_suspend()`, `set_end_time()`, `set_browser_proxy()`, `set_egress_proxy()` | `update_computer` | `computers rename`, `resize`, `idle-suspend`, `browser-proxy set`/`clear`, `egress-proxy set`/`clear` | `browser-proxy set`/`clear`, `egress-proxy set`/`clear` |
| Wait until the computer is ready | `waitForGuest()`, `waitForDesktop()` | `wait_for_guest()`, `wait_for_desktop()` | `wait_for_computer` with `until: "guest"`, which on Linux also waits for the desktop session | `computers wait --until guest` or `--until desktop` | — |
| The windows after an input action | `{ context: true }` on an input method, e.g. `click(x, y, [], { context: true })` | `context=True` on an input method, e.g. `click(x, y, context=True)` | `context: true` on an input tool | — | — |
| Public URLs | `publicUrls()`, `createPublicUrl({ port, label, access })`, `updatePublicUrl(urlId, { port, access })`, `deletePublicUrl(urlId)` | `client.public_urls.list(id)`, `.create(id, port, label=…, access=…)`, `.update(id, url_id, port=…, access=…)`, `.delete(id, url_id)`; also handle methods | `list_public_urls`, `create_public_url`, `update_public_url`, `delete_public_url` | `computers urls list`, `create`, `update`, `rm` | — |
| Credential gateway | `credentialGatewayBindings()`, `createCredentialGatewayBinding({ secretId, origin, pathPrefix, methods, authHeader })`, `deleteCredentialGatewayBinding(bindingId)` | `client.credential_gateway.list(id)`, `.create(id, secret_id=…, origin=…, path_prefix=…, methods=…, auth_header=…)`, `.delete(id, binding_id)`; also handle methods | `list_credential_gateway_bindings`, `create_credential_gateway_binding`, `delete_credential_gateway_binding` | `computers gateway list`, `create`, `rm` | — |
| Read the account's audit log | `account.auditLog.list({ … })`, `account.auditLog.export({ … })` | `account.audit_log.list(…)`, `account.audit_log.export(…)` | `list_audit_log` | — | — |
| Read a pending account closure, and cancel it | `account.closure()`, `account.cancelClosure()` | `account.closure()`, `account.cancel_closure()` | — | `closure get`, `closure cancel` | `closure get`, `closure cancel` |
| Read and change the account's policy switches | `account.policy()`, `account.updatePolicy({ … })` | `account.policy()`, `account.update_policy(…)` | — | — | — |

## Design notes

**This SDK binds only to the public `/api/v1` surface, never to anything behind
it.** That boundary is deliberate and load-bearing: the public surface exposes a
deliberately narrower object than the platform holds internally, and the
internals are free to change shape without this SDK having to care.

Practically: if something the SDK needs isn't in `/api/v1`, the fix is to add it
there, not to reach past it. `tests/test_surface.py` enforces this — it exercises
every method that makes a request, for **both** clients, and asserts each call
lands on an allowlisted route, so drift fails here rather than in a user's hands.

Drift has two directions, and that test pins both. `ALLOWED` mirrors the
platform's v1 route table in full, and `UNIMPLEMENTED` names the part of it
this SDK does not reach — currently just `POST chat/completions`, and that one
by choice rather than by lag: a caller who wants an OpenAI-shaped door already
has an OpenAI client to point at it. Without the second set the first proves
nothing over time: "every call lands on an allowlisted route" stays true no
matter how far behind the client falls, so closing a gap means deleting a line
from `UNIMPLEMENTED` rather than nobody noticing.

A mirror nobody compares is a comment, though. `scripts/check_surface.py` does
the comparison against the platform's published surface manifest — a file the
platform generates from its own tables and commits like a lockfile — whenever a
checkout of the platform is available to it (next door, or wherever
`MANDALA_PLATFORM_REPO` points — a maintainer's setup, not something a
contributor needs), and says so and exits 0 when it is not. A manifest it cannot
read is a failure, never a comparison of nothing. The suite runs it too: `pytest`
skips it where the platform is not checked out and fails on drift where it is.

Response objects keep the raw payload in `.raw`, so a server that starts
returning more fields does not break older clients. `.raw` is evidence rather
than identity: it takes no part in `==`, so two records this SDK reads the same
way are equal even when the platform sent one of them a field neither models.
The payload is still there to read. It is out of `hash()` for the same reason,
which makes most models usable in a set or as a mapping key — though one whose
own content is a list, like a `Webhook`'s `events`, stays unhashable because a
list is.

### Keeping sync and async honest

Two implementations of one API drift. The defence is structural rather than
diligent:

- Paths, request bodies, and argument validation live in `_api.py`; both clients
  call the same functions, so neither can invent its own URL or payload.
- Field accessors live in one `ComputerFields` base shared by both handles.
- Auth, URL building, and status→exception mapping live on one transport base.
- `tests/test_parity.py` asserts the two expose the same method names with the
  same signatures, that every async IO method is a coroutine, and that the field
  accessors are literally the same objects.
- `tests/test_surface.py` asserts both clients hit *exactly the same routes* —
  not merely that each stays inside the allowlist, which a client that silently
  skipped a call would also satisfy.

What is left duplicated is the awaits, which is the irreducible part.

## Development

```sh
python -m venv .venv && .venv/bin/pip install -e ".[dev]"
.venv/bin/python -m pytest
.venv/bin/ruff check .
.venv/bin/mypy
.venv/bin/python scripts/check_surface.py   # the drift check on its own, with output
```

## Large resumable uploads

An explicit `upload_id` resumes an existing receipt; 404 stays a refusal, never a restart. Typed API and validation errors keep their classes. The SDK tags errors, including cancellation, with `upload_id` when the exception permits attributes. Asyncio can replace cancellation exceptions across task boundaries (notably on Python 3.10), losing that attribute; catch inside the upload coroutine to inspect it, or retain the ID before starting. For guaranteed recovery after cancellation, choose an ID and stage the first chunk with `write_file_chunk` before calling `upload_file` with that ID. A create-only publish still checks the destination atomically, so another writer can occupy it after staging began.

Linux computers with Python 3 support files up to 2 GiB using `upload_file`. It reads a seekable binary source in 4 MiB chunks. The sync and async clients have the same methods; async file reads run in a worker thread. Cancellation waits for an active source read to finish before returning, so the source can safely be closed or reused. Keep the source unchanged.

A busy chunk refusal is waited out and resent from the status the server reports: a `429` while another chunk for this computer or account is in flight, and a `503` with no `reason` (the host's upload buffers are all in use by other uploads) or `reason` `"contention"` (its guest-agent reply pool is full). A `503` with no `reason` can also be a lost answer for a chunk that was staged, so the status is read even when the refused chunk is the first one: a `404` there resends from offset 0, and an upload that already published returns its receipt. Each wait honours `Retry-After` (else 5 s, at most 30 s); after 12 in a row the last refusal is raised. A `503` with `reason` `"draining"`, or any other refusal, ends the upload at once.

```python
with open("dataset.bin", "rb") as source:
    done = computer.upload_file(
        "/tmp/dataset.bin", source, size=os.fstat(source.fileno()).st_size, overwrite=False
    )
computer.cancel_file_upload(done.path, done.upload_id)  # receipt only, never destination
```

Import `os` for this example. `MandalaError.upload_id` is the identity to retain after a failure; pass it as `upload_id` with the same source to resume from server status. `write_file_chunk`, `file_upload` and `cancel_file_upload` expose the protocol directly. Chunks are at most 8 MiB, and each must arrive within two minutes with no 60-second gap: on a link slower than about 34 KiB/s, send smaller chunks with `write_file_chunk` instead of `upload_file`. Staging and completion receipts stay on the guest disk until cancelled; they do not expire automatically. Ordinary `write_file` remains capped at 64 MiB. Older hosts refuse the new endpoint without falling back to a truncating write.

## License

MIT — see [LICENSE](LICENSE).
