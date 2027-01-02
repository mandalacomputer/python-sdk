# Changelog

Notable changes to `mandala-computer`. Dates are release dates; the format
follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this
project is pre-1.0, so a minor version may carry a behaviour change.

The reasoning behind a change lives in its commit message rather than here.
This is the summary you read to decide whether to upgrade.

## [Unreleased]

## [0.38.1] - 2027-01-02

### Fixed

- `launch()`, `wait_until_running()` and `wait_for_guest()` (sync and async)
  raise `MandalaError` with `secrets_error` as soon as they read a computer that
  was stopped because its secrets could not be delivered. They used to report
  only a failed boot, or wait for the whole `timeout` and raise `TimeoutError`.
  A `secrets_error` left from before a start you have just sent is not taken
  for that start's.
- `launch()` (sync and async) waits for secrets that the create's answer or any
  read since named. It used to return without that wait when the last read before
  it left the bindings out.
- The docs of `create()` say that a macOS computer with secrets can answer
  `stopped` while its boot is beginning, and the docs of
  `MandalaError.idempotency_key` name every error that carries one.

## [0.38.0] - 2026-12-27

### Added

- `api_keys.revoke()` answers `public_urls`, the public URLs made or changed
  through the revoked key, which the revoke leaves open;
  `mandala-py api-keys revoke` names the ones still public, or says that the
  answer did not list them, and includes the list in `--json`.

### Fixed

- `suspend_not_started(err)` is `True` for the 507 `insufficient_storage` a
  macOS computer answers when it lacks the disk space to suspend: that answer
  now carries `suspend_outcome: "not_started"`. The docs also say that this 507
  and a macOS 503 `suspend_failed` need a new idempotency key to try again: the
  same one answers 409 `idempotency_outcome_unknown`.
- `Computer.suspend()` (sync and async) widens finite read/write timeouts to at
  least 1880 seconds. The platform answers only once the computer's memory is
  saved, which can take minutes; the default 60 seconds could raise
  `RequestTimeoutError` for a suspend that then succeeded. Larger or disabled
  timeouts, and connect/pool limits, are unchanged.
- On a macOS computer `wait_until_running()`, `wait_for_guest()` and `launch()`
  (sync and async) wait up to 300 seconds by default, because a Mac can take
  about five minutes to boot. They used to give up after 120 or 180 seconds
  while the boot was still going. Other computers keep the same defaults, and a
  `timeout` you pass is used as it is.
- `launch()` (sync and async) of a macOS computer without secrets whose create
  answers `stopped`, because its start was refused, raises `MandalaError` naming
  the computer at once. It used to wait for the whole `timeout` and raise
  `TimeoutError`.
- `MandalaComputerToolset` and `AsyncMandalaComputerToolset` on a macOS
  computer: the README and docstring now say that `zoom` always fails there
  (withhold it with `configs`), that `hold_key` is at most 10 seconds and that
  `type` is ASCII only; a longer `hold_key` is refused with the 10-second limit
  instead of the 30-second one.
- `mandala-py terminal` no longer says that only Linux computers have terminals:
  a macOS computer has one, and a Windows computer does not.
- The `suspend()` docstrings (sync and async) and the README say that a macOS
  computer with secrets bound cannot be suspended (`ConflictError`, `code`
  `secrets_bound`, `reason` `unsupported`), and that a stop and a start does not
  change that while a secret is bound. They used to give a stop and a start as
  the remedy.
- Documentation for `screenshot()` and `screenshot_info()`: a suspended macOS
  computer has no saved picture, so every screenshot of one raises
  `ConflictError` with `reason` `"unavailable"`; start it first.
- Documentation for `rename()`, `resize()`, `set_idle_suspend()`,
  `set_end_time()`, `set_browser_proxy()` and `set_egress_proxy()`: a macOS
  computer refuses all of them with a `ConflictError` whose `reason` is
  `unsupported_on_macos`.
- Documentation for `clipboard()`, `set_clipboard()` and `paste()` (sync and
  async), `VncConnect` and the README: none of the three works on a macOS
  computer, which refuses them with `reason` `unsupported_on_macos`, and
  `type()` takes ASCII only there. The README said the clipboard works on every
  computer.
- Documentation for `click()` and `scroll()` (sync and async) and the README:
  without a coordinate, a macOS computer acts where the API last put the pointer,
  and refuses the action with a 400 while the cursor position is not known, as on
  a new computer.
- Documentation for `click()`, `right_click()` and `middle_click()` (sync and
  async): a macOS computer ignores `count` and clicks once; use `double_click()`
  or `triple_click()` for a left multi-click there.
- `hold_key()` documents its limits: 30 seconds, or 10 on a macOS computer.
- Documentation: on a macOS computer `type()` returns `"vnc"`, and every
  completed action of an `input_batch()` reports that mechanism, not only a
  `type`. A `wait` there also sets `waited_ms`.
- Documentation for `input_batch()` (sync and async) on macOS computers: a
  `screenshot` action stops the batch there; `wait_for` checks, `back` and
  `forward` buttons, non-ASCII text and fractional coordinates refuse it; and
  coordinates outside the screen fail when that action runs.
- Documentation for macOS computers: an account's Mac holds at most two
  computers, stopped and suspended ones included. A create or clone past that is
  a 503 with `code` `host_full`, which clears when one is deleted, not when one
  stops. The README also says to compare the sizes before deleting a computer to
  clone a snapshot, because it frees only its own memory.
- Documentation for `create()` and `start_error` (sync and async): a macOS
  create without secrets never sets `start_error`, and a Mac boot that fails
  after the create answered is not reported there. Read `status` instead.
- The `start()` documentation (sync and async) now says that `resume_only=True`
  on a suspended macOS computer waits until it is running, and raises
  `ConflictError` if it does not come up.
- Documentation for macOS computers: file transfer, `list_directory()`,
  `mandala-py scp` and the snapshot schedule methods are refused there with a
  `ConflictError` whose `reason` is `unsupported_on_macos`, and the README lists
  every feature a macOS computer refuses.
- The `ConflictError` docstring and the README name all three 409s with no
  `reason` that can end without a change from you: `TRIAL_CREATE_PENDING`,
  `store_not_encrypted`, and a macOS create refused because the Mac assigned to
  the account is out of service. They named only the first. `is_transient()` is
  unchanged and answers `False` for all three.
- Documentation for `wait_until_built()`: it waits for any computer that reads
  `building`, which includes a macOS computer that is booting. It was said to
  return at once for anything but a clone.
- `mandala-py guest-token` on a macOS computer says that the setting has no
  effect there, instead of telling you to fetch a token from an address that
  never answers. The docstrings and README say the same, list every way a guest
  token ends early (such as an SSH key being removed or a member's role
  changing), and say to fetch again with `Mandala-Metadata-Refresh: true` after
  a 401. The `ssh_keys.remove()` docstring says that removing a key ends the
  guest tokens of the computers it could log in to.
- The `api_keys.revoke()` docstring (sync and async) and the README say that
  revoking a key also ends guest tokens on the computers it could reach, with
  none issued there for ten minutes, and pauses the agent schedules that act as
  it, and how to rotate a key without pausing them. For a key that had already
  expired, guest tokens ended at its expiry, and revoking it later does not end
  the ones issued since.
- The docstring of `VncConnect` and the README say when desktop credentials are
  reissued: not only on a restart, but on a workspace move and, on every
  computer of the account, on membership, suspension, leaked-credential, seat
  and required two-factor changes. They used to say only that both end when the
  computer restarts.
- Documentation for `vnc.url`, `vnc.view_url` and `vnc.embed_url`: how many
  desktop connections a computer and an account can have open at once, and the
  409 that refuses one past the limit.
- Documentation for `account.update_policy(require_mfa=True)`: while anyone on
  the account has no two-factor authentication it reissues the desktop
  credentials of every computer, so saved desktop URLs and published
  `embed_url`s stop working, and the SSH keys of people without it are refused.
- Documentation for `SshAccess`: `key_count` counts the keys of people who have
  not set up two-factor authentication on an account that requires it, although
  those keys cannot log in. `keys_pushed` is the keys that can log in, and it
  is lower than `key_count` in that case as well as past 200 keys.
- Audit-log gaps: `AuditGap.reason` and the README describe
  `row-limit-sign-ins` and `row-limit-switches`, and say that `row-limit` now
  means other entries were removed once no refused entry, sign-in or account
  switch was left to remove.
- Documentation for `AuditEntry.target`: most entries about the account as a
  whole carry the account's own id (`acc-…`), not `None`. `None` means the
  entry names no one thing, such as a sign-in, an audit log export or an early
  removal of stored results.
- Documentation for the audit log: it also covers password and two-factor
  changes, SSH keys, reissued desktop credentials and what the platform did on
  its own, and `actor.ip` is `None` when the address was not known and on
  accounts other than the one the person was working in.
- Documentation: a webhook subscription is also disabled (`creator_removed`,
  `key_revoked`) when the person or key that last turned it back on is removed,
  made a viewer or revoked as leaked, not only the one in `created_by`. No
  field names that person or key.
- The rate-limit costs in the README and in the `RateLimitError` docstring name
  every call that costs 25 units (the audit log, and writes to public URLs, API
  keys, agent schedules, snapshot schedules and webhooks), and `account.read()`
  at 10. They named only `usage.read()` and `credits.read()` at 25.
- `mandala-py scp --upload-id` with a file of 64 MiB or less to a Windows
  computer says that resumable uploads are for Linux computers only
  (`invalid_arguments`). It used to say that the file exceeds 64 MiB
  (`too_large`).
- The README and `InsufficientCreditsError` no longer say a funded agent run
  needs $0.02 or that each model call reserves a flat $0.25. The first call
  needs about $0.03 on `claude-sonnet-5-5` or $0.06 on `claude-opus-5-5` with a
  short prompt, more with a long one. Each call reserves its estimated input and
  longest answer, at least $0.25, or what is left of the credit or
  `max_cost_usd` when less.
- The docstrings and README describe `max_cost_usd` as the budget each model
  call of a funded run is sized to, and say that `max_cost` and
  `credits_exhausted` also end a run whose last answer was cut short, so `text`
  may be incomplete. A prompt or history that does not fit under the cap ends
  with `max_cost` and no steps, even when the credits are also too low.
- The help of `mandala-py agent schedules create` and `update` no longer calls
  `--max-cost-usd` the most a run may spend. It is the run's budget: no model
  call that does not fit in what is left is started, but the last one is charged
  in full and can go over it.
- Documentation: the credit check before a funded agent run counts the prompt
  only. When the credits do not cover the conversation history, `agent_stream()`
  yields `AgentFailed` (402, `top_up_url`) and a background run ends `failed`
  with `error.top_up_url`, rather than raising `InsufficientCreditsError`.
- The documentation of `AgentStep.error` no longer says that the run always
  continues after it: on an OpenAI run a failed input batch or `bash` call ends
  the run as a failure.
- The README and the docstrings for background agent runs say that each step's
  screenshot is kept with the run for up to seven days, for replay in the
  dashboard, and is deleted with the run and with its computer.
- The `events()` and `wait_for()` docs state the limits of 8 event streams per
  computer and 128 per account on one server, and that a stream past either
  raises `MandalaError` and is not retried.
- The README section on pointing an OpenAI client at `chat/completions` says
  that those runs are kept in threads by default (`agent.thread_id`), how to
  continue one with `thread_id`, and how to keep nothing with `store: false`.
- Documentation for the retained quotas: a capture or publish that just failed
  is charged but not listed, and is usually cleaned up within seconds, so a
  quota refusal right after one clears by itself.
- Documentation for `snapshots.retention()`: moving to a smaller paid plan
  deletes the automatic snapshots outside its window within about an hour, and
  what is kept after a subscription lapses, and when a smaller plan bought
  meanwhile lapses too.
- Documentation for `create_credential_gateway_binding()` (sync and async) and
  the README: a binding needs an active account with a plan, a trial or pay as
  you go.
- `Computer.clone()` and `snapshots.clone()` (sync and async) and the README say
  what a clone does not take from its source: the idle-suspend override, the
  snapshot schedule, the end time, the browser proxy and the egress proxy are
  unset on it, and it has no secrets bound unless a memory snapshot was cloned
  with `inherit_secrets=True`.
- The docstring of `Computer.secrets_error` says that restoring a memory
  snapshot also clears it, not only the next delivering start.
- Documentation for `credits.read()`: after a plan renews,
  `grant.granted_micros` is 0 until the renewal invoice is paid, usually about
  an hour, and for as long as the payment is declined.
- The documented codes of a failed operation (`OperationError.code` and the
  README) include `restore_failed`: a snapshot restore that was accepted and
  then did not finish.

## [0.37.0] - 2026-12-23

### Fixed

- `wait_until_running()`, `wait_for_guest()` and `launch()` (sync and async)
  raise at once when a macOS computer that was booting reads `stopped` or
  `suspended`: its boot failed, or it was stopped. They used to poll for the
  whole timeout and report it as still stopped.
- `launch()` (sync and async) resent under its key starts a macOS computer that
  has since been stopped or suspended, but not one whose boot it saw fail. It used
  to wait out the timeout without starting it.
- The message of a `GatewayTimeoutError`, the docstrings and the README no longer
  say that the hosted API ends a silent request after about two minutes. It waits
  for `exec()` up to its `timeout` and for `agent_once()` until the run ends; only
  a proxy on the way or a client-side timeout ends one sooner.
- Documentation for macOS computers: `building` while one boots (allow about five
  minutes), secrets at create and where their files are, screenshots that ignore
  every shaping parameter, a snapshot or a clone that needs a stopped computer
  with no saved session, the 507 that `suspend()` can raise, and a screen size
  that is not chosen at create.
- Documentation for `exec()` and `start_exec()`: a Windows command must be a
  single line, and `start_exec()`, `open()` and `desktop=True` work on Linux
  computers only.
- Documentation for snapshots and schedules: the 503 from `snapshots.delete()`
  that means nothing was deleted, when a schedule's window is captured late,
  tomorrow or not at all, and what `retention()` reads on a trial or on pay as
  you go.
- Documentation for templates and builds: the member role they need, how kept
  builds use the storage pool, the daily build allowance, the 90 days a build's
  output is kept, and when `Template.desktop` is `None`.
- Documentation corrected for: a `close` that leaves a window open, a computer
  that must stay stopped while `relocate()` moves it, time limits on file
  transfers, the 1000-thread limit, retained results and artifacts removed before
  `expires_at`, why an agent schedule pauses itself, and idle suspension, which a
  host can have switched off.
- `wait_for_secrets()` (sync and async) on a suspended computer no longer says that
  `start()` delivers its secrets. The message says that `start()` resumes it with
  the values it already held, and that `stop()` then `start()` delivers the latest
  but discards the saved session. It is still a `MandalaError`, raised at once.
- Documentation for secrets. On a macOS computer a replaced value is never sent
  while it runs, `restart()` is refused while secrets are bound (stop it, then
  start it), and files are under `/var/run/mandala-secrets/files`. On Linux a
  replaced variable reaches every `exec`, not only `desktop=True`. Starting a
  suspended computer delivers nothing: it resumes with the values it already held.
  The restart that delivers a new value ends the running programs, so save the open
  work first. `secrets.delete()` makes suspended sessions and memory snapshots
  saved with the secret unusable even if it was unbound first, and cuts off a
  computer whose egress proxy signs in with it. `mandala-py secrets rm --help`
  says so too.
- Documentation for `usage.read()`: a `degraded` window that includes written-off
  history stays degraded, so do not poll until it is `False`; macOS computers are
  in no total, and neither flag is set for it; the default window is at most the
  last 62 days; on pay as you go compute and disk are priced from these figures.
  `UsagePeriod.source` can be `subscription-projected`, whose `end` is an
  estimate, and `calendar-month` does not mean there is no subscription.
- Documentation for `credits.read()`: a downgrade lowers `granted_micros` and can
  add a `clawback` entry and debt; `lot_id` is always `None` on `debit`, `compute`
  and `clawback`; `available_micros` leaves out compute not yet charged;
  `burn_micros_per_hour` leaves out macOS computers, whose daily charge
  `runway_seconds` allows for.
- Documentation for webhooks: macOS computers send no events, and Windows
  computers never send `window.*`, `clipboard.changed`, `computer.ready` or
  `process.exited` (`mandala-py webhooks create --help` says so too); events from
  inside a computer are rate limited and not sent over 16 KiB; a test delivery has
  no `seq` or `cursor`, and a delivery `cursor` beginning `test:` or `body:` is
  not a stream position.
- Documentation for public URLs: macOS computers do not support them
  (`UNSUPPORTED_ON_MACOS`), a stopped or suspended computer's URL answers 503 and
  is never resumed by traffic, a request ends after five minutes, and a new
  account's URLs show a browser a warning page first.
- Documentation for errors and retries: the rate limit is counted in cost units
  and one API key gets half of it; a 504 can be the platform's own deadline, after
  which the work may have happened; `MACOS_LICENCE_REQUIRED` also refuses a clone;
  a changed `expect`, a restart of a suspended computer and a suspend of a stopped
  one do not clear by waiting; and a create or clone resent under its key after a
  `5xx` returns the computer once the platform knows which one it made.
- Documentation corrected for: which operations are still `running` when their
  call returns, the SSH keys removed when the API key that added them is revoked,
  the 32 connections a computer may hold open to the API, and a `mandala-py
  terminal` that stops reading its output, which is disconnected and gets only the
  last 128 KiB replayed.
- `context=True` on a click, a keystroke, `type()` or `input_batch()` on a macOS
  computer (sync and async) no longer raises `MandalaError` after the action was
  carried out. It returns an `InputContext` with `windows=None` and an `error`,
  as it does wherever the windows cannot be read.
- `mandala-py terminal` no longer types the local terminal's answers to old
  queries into the shell when it reattaches: cursor position, device, colour and
  similar queries in the replayed output are not passed on to the terminal, and
  removing one never joins the output around it into another.
- `mandala-py terminal` now says why a session ended: the platform's message
  when it refuses or closes one (for rejected input, with a warning that input
  already accepted may still run), the reason when another connection takes the
  session, and a line when the shell ended before some input reached it. The
  first two used to print only `detached`. The exit status is unchanged.
- `mandala-py terminal` with a viewer's credential says that a terminal needs a
  member's or owner's key, instead of suggesting that the server is too old.
- `snapshots.restore()` (sync and async) gives the request itself the call's
  `timeout`, 45 minutes by default. Restoring a disk snapshot onto a Linux
  computer that holds secrets is answered only once the restore has finished,
  so one longer than the client's 60 seconds raised `RequestTimeoutError` while
  it carried on. With `wait=False` the client's own timeout still applies. A
  `KeyboardInterrupt` or task cancellation before the platform has answered now
  carries the restore's `idempotency_key`, so a retry can use it instead of
  starting a second restore.
- `mandala-py ssh`, `ssh --setup` and `ssh-access` on a macOS computer say that
  macOS does not support SSH, instead of advising to create a new computer.
- A 402 that ends an OpenAI agent run because your Mandala plan or pay-as-you-go
  balance does not allow a computer suspended during the run to resume is now
  `PlanLimitError`, not `ModelProviderError`. `ModelProviderError` is a 402
  whose message starts with `model API: `.
- `is_transient()` answers `False` for any failure that ends an agent run after
  it has taken a step, whatever its status or `reason`. A 409 with `reason`
  `contention` or `starting` from `agent_once()` answered `True`, and running
  the prompt again repeated the steps. A 429 from `agent_once()` whose body was
  cut short answers `False` too, because it may have listed steps.

## [0.36.2] - 2026-12-20

### Fixed

- In the OpenAI Agents sandbox, the wait for a command's output log that the
  computer has not created yet now stays within its 30 second cap: no pause
  runs past what is left of it, where before the last pause could overrun the
  cap by up to a second plus another round of reads. A log that cannot be
  opened after part of the command's output was already read in the same round
  now fails at once with `ExecTransportError`, instead of after another round.

## [0.36.1] - 2026-12-20

### Fixed

- The OpenAI Agents sandbox no longer ends a command with `ExecTransportError`
  when its output is read before the computer has created the command's output
  log (409, code `output_unavailable`, with no reason the output was lost).
  While the command is running and nothing has been read from its log yet, it
  waits and reads the same output again, for about 30 seconds and never past
  the command's timeout, which ends it with `ExecTimeoutError` as for any
  command that runs too long. Output reported lost, and a log that cannot be
  opened after the command exited or after it was read, still fail at once.

## [0.36.0] - 2026-12-19

### Fixed

- `events()` and `wait_for()` on a macOS computer (sync and async) end at once
  with a settled error saying the computer runs macOS and has no event stream,
  instead of suggesting an outdated host or a watch-only credential.
- `upload_file()` (and `mandala-py scp` of large files) now recovers when the
  computer is suspended as a chunk arrives (409, reason `contention`) instead
  of raising a conflict: it waits, reads the upload's status (which resumes the
  computer) and resends from the offset it reports, within the same budget of
  refusals in a row. `write_file_chunk()` still never retries.
- `is_transient()` now returns `True` for a 503 with reason `contention` from
  `window_action()` and `create_browser_connection()`, sync and async, as it
  already did for `set_clipboard()`. These are refused before anything reaches
  the computer, so sending the same request again after `retry_after` is safe.
  The same 503 from `exec()` is still not transient.
- `Computer.vnc` is no longer `None` for a viewer-role caller: the platform
  sends that caller only the watch-only half, and it now decodes with
  `view_url`, `view_token` and `embed_url` set and `token`, `url`,
  `terminal_url` and `events_url` empty. `None` still means no connect surface
  at all. An event wait from such a key ends with the watch-only answer rather
  than retrying as if the host were unreachable.
- Create-only chunk uploads (`write_file_chunk(..., overwrite=False)` and
  `upload_file`) no longer report a staged-offset conflict as a create-only
  refusal: a chunk 409 with no reason is raised as `ConflictError` with the
  platform's own message, whatever `overwrite` was sent. Read `file_upload()`
  and resend from its offset. `CreateOnlyConflictError` is now raised only by
  the single-request `write_file`.

### Documentation

- `RateLimitError.retry_after` is `None` on a 429 the platform's edge answers
  before the request reaches the API, which has no `Retry-After`,
  `RateLimit-*` headers, JSON body or request id: back off yourself, doubling
  the wait.
- `store_not_encrypted` is a 409 on a create or clone and a 503
  (`UnavailableError`, with `code` set) on `builds.start()`, where nothing was
  sent and no build was charged.
- `VncConnect.events_url` is empty on macOS computers as well as Windows ones.
- A credential-gateway secret's value may end in one line break (`\n` or
  `\r\n`), which is allowed and never sent; the docs used to say a trailing
  newline was refused.
- Audit-log gaps: the three reasons (`store-unavailable`, `row-limit-refused`,
  `row-limit`) are described, including that a `store-unavailable` gap goes
  away once its entries are written; `gaps` lists at most the 20 most
  recently ended gaps (plus one for entries still waiting), so ask again with
  a narrower window to find others.
- Which operating systems a computer can run: macOS on request (pay as you go
  after accepting Apple's licence), Windows only by a grant to the account,
  never by a plan; `capabilities.windows` no longer reads as a plan setting.
- Public URLs: a private URL opens only for an account API key with no expiry
  (a workspace-scoped or computer-limited key only on its own computers) or a
  dashboard browser sign-in; a key that expires or a guest token gets 401, and
  creating or changing a URL with a key that expires raises
  `PermissionDeniedError` (403).
- A memory snapshot of a computer that is not running raises `ConflictError`
  (409, reason `"unavailable"`, final), not a 400.
- `snapshots.restore()` on a macOS computer returns once the restored disk is
  in place and its boot has started, not finished: poll the computer while it
  reads `starting`. The wait itself is unchanged.
- On a macOS computer, restoring, cloning or deleting a snapshot still being
  captured raises a retryable `ConflictError` (reason `contention`) rather
  than `NotFoundError`.
- `builds.list()`: which unreachable hypervisors fail the listing, and why a
  partial build listing still carries no marker rows.
- A key minted by a key that expires gets that key's expiry when none is
  given, and asking for a later expiry raises `PermissionDeniedError`.
- `workspaces.delete()` and `mandala-py workspaces rm` (help, `--yes` and the
  confirmation message) say that deleting a workspace also deletes the webhook
  subscriptions confined to it, with every delivery record they hold, pending
  ones included; the answer counts only revoked keys, and account-wide
  subscriptions are untouched.
- `builds.start()`: a build secret that cannot be delivered is a final 409 with
  reason `unsupported`, not a retryable one; other build 409s are told apart by
  reason (`contention` is worth retrying, `unsupported` is not).
- `resize()`: only a running computer is refused (reason `running`). A
  suspended computer is accepted and loses its saved session; a memory
  snapshot taken before a resize cannot be restored afterwards.
- `set_ssh_access()`: names every key a computer does not accept (pending
  invitations, suspended sign-ins and seats, a suspended account, and members
  without a second factor while the account requires two-factor
  authentication), refused at every connection.
- `SshAccess.key_count`: keys of people whose sign-in or seat is suspended are
  not counted, and no keys are counted while the account is suspended. The
  count still includes keys refused only for a missing second factor, so a
  positive count does not promise a login.
- `ConflictError`: a 409 that clears by waiting carries reason `contention` or
  `starting`; one with no reason does not, apart from the documented codes
  (`TRIAL_CREATE_PENDING` among them).
- `PlanLimitError`: `STORAGE_OVER_PLAN` also refuses a resume, including any
  call that would wake a suspended computer.

## [0.35.0] - 2026-12-13

### Added

- `Computer.out_of_memory` (and on `AsyncComputer`): an `OutOfMemory` with
  `reason` (`memory_limit` or `host_memory`, an open set) and `at`, set only on
  a `stopped` computer whose last run its host ended for want of memory. Its
  disk is intact, what was only in memory is lost, and it can be started again
  at once. `None` otherwise and on a platform that predates the field.
- `AuditLogExport.filename`: the name the platform gave the export in its
  `Content-Disposition` header (`audit-log.csv` or `audit-log.jsonl`), or
  `None`, as the TypeScript SDK already reads it.

### Changed

- **`upload_file()` waits out a busy `503` instead of failing.** A chunk or
  status read refused with `503` and no `reason` (the host's upload buffers
  are all in use by other uploads) or `reason` `"contention"` (its guest-agent
  reply pool is full) is now waited out like a `429`: `Retry-After` (else
  5 s, at most 30 s), then read status and resend from the reported offset,
  within the same budget of 12 waits in a row. A `503` with no `reason` can
  also be a lost answer for a chunk that was staged, so the status is read
  even when the refused chunk is the first one: a `404` resends from offset
  0, and an upload that already published returns its receipt instead of a
  `409`. A `503` with `reason` `"draining"` or a `suspend_outcome` still ends
  the upload at once. Sync and async.

## [0.34.0] - 2026-12-12

### Added

- `SocketTarget` is exported, with a new optional `credential`: a URL
  callable you hand an `EventStream` or `AsyncEventStream` can answer
  `SocketTarget(url, subprotocol_auth, credential)` instead of a bare string,
  and the stream then sends `credential` as the `mandala.auth.` subprotocol
  entry wherever `subprotocol_auth` is `True`, with any `token` taken out of
  the URL. Its repr shows neither the URL nor the credential.

### Changed

- **The socket credential is taken from the field that carries it, not out of
  the URL.** `Computer.events()` (sync and async, and what is built on it) and
  `mandala-py terminal` read the credential from `vnc.token` and, wherever
  `vnc.subprotocol_auth` is `True`, send it as the `mandala.auth.` subprotocol
  entry with every `token` taken out of the URL. A returned URL with no
  `token` is the normal case and opens exactly as one that carries it does;
  if the URL's `token` and the field differ, the field's credential is the one
  sent. Before this release they read the credential out of the URL's `token`
  parameter, so a URL without one fell back to the URL form and could not
  authenticate.

### Deprecated

- **A socket credential in the URL's `token` query parameter, on the
  platform: deprecated as of 2026-12-12, refused from 2027-01-11.** From that
  date the platform refuses a desktop, terminal or event-stream socket that
  presents its credential only as `?token=`, with the `401` a missing
  credential gets; the credential has to arrive as the `mandala.auth.`
  subprotocol entry described under `vnc.subprotocol_auth`.
  `Computer.events()` (sync and async) and `mandala-py terminal` already send
  it that way wherever `vnc.subprotocol_auth` is `True` (since 0.33.0), taking
  it from `vnc.token` whether or not the URL carries `?token=` (since this
  release). What still sends `?token=`, and so stops working on that date:
  - **A computer whose `vnc.subprotocol_auth` is `False`.** For it,
    `events()` and `mandala-py terminal` open the URL as returned, because
    offering a subprotocol the computer does not advertise fails the
    handshake; from 2027-01-11 that is refused too. Upgrading does not change
    this path. Check before that date that the computers you use report
    `subprotocol_auth` `True`, and contact support about any that do not.
  - **An `EventStream` or `AsyncEventStream` you construct yourself with a URL
    callable that answers a plain string.** A string is opened as it is, with
    its `?token=` if it has one, whatever the computer advertises. Answer a
    `SocketTarget(url, subprotocol_auth, credential)` instead, or use
    `Computer.events()` / `AsyncComputer.events()`, before that date.
  - **Your own client opening `vnc.url`, `vnc.view_url`, `vnc.terminal_url` or
    `vnc.events_url` as returned.** Open it without `token` and offer the
    credential from `vnc.token` (`vnc.view_token` for `view_url`) as the
    subprotocol entry, as the README shows under "Showing somebody the
    desktop".
  - **0.32.0 or older**, which always sends `?token=`: upgrade.

## [0.33.0] - 2026-12-12

### Changed

- `snapshots.restore()` (and the same on `AsyncClient`) no longer holds one
  request open for the whole restore (OPL-6761). It sends
  `Prefer: respond-async`; a platform that accepts the restore and answers
  `202` before it ends is waited on through the restore's operation, so the
  call is still done when it returns, and a restore that fails raises
  `OperationFailedError` with the platform's `code` (`restore_failed`, `lost`,
  ...). A `200` (a restore already finished, or a platform that does not
  answer early) returns at once as before. New keyword arguments `wait=True`,
  `timeout` (default 2700 seconds, since a large restore can take tens of
  minutes) and `poll`; `timeout` and `poll` are checked before anything is
  sent. `wait=False` returns the answer as soon as it lands. A `202` that
  carries no usable `operation_id` has nothing to wait on: `wait=True` raises
  `OutcomeUnknownError` (the restore may still be running; read the
  computer), while `wait=False` returns the answer as it is. An error raised
  while waiting (`TimeoutError`, `OperationFailedError`, a failed read) keeps
  its class and carries the restore's `idempotency_key`, so a retry under it
  gets the first restore's answer instead of starting a second restore. An
  `operation_id` that cannot name an operation (such as `..`) counts as none.
  A `KeyboardInterrupt`, or on `AsyncClient` a cancellation, during the wait
  is re-raised unchanged with `idempotency_key`, `operation_id` and `ack`
  added to it as attributes; the restore itself keeps running. A second
  restore of the same computer while one runs is a `ConflictError`.
- `Computer.events()` (sync and async) and `mandala terminal` now carry the
  socket credential as a subprotocol entry when the computer's `vnc` object
  says `subprotocol_auth: true`: the URL is opened without its `token`
  parameter (the resume cursor, nominated trees, session and size stay in it),
  offering `mandala.v1` and `mandala.auth.<credential as unpadded base64url>`.
  A credential there stays out of the request line that proxies and access
  logs repeat. Without the flag nothing changes: the URL is opened as returned
  and no subprotocols are offered. The flag is read on every (re)connect from
  the same response as the URL. A stream built over your own URL callable
  that answers a plain string keeps the URL form. Neither path prints the
  entry. (OPL-7236)
- When the event stream offers the credential as a subprotocol, the async
  client refuses a redirect to another origin rather than offering the
  credential there; a same-origin redirect is still followed. The URL form
  follows redirects as before. (OPL-7236)
- The event stream and `mandala terminal` now hand `websockets` a logger that
  blanks `token` query values and `mandala.auth.` entries, so its `DEBUG`
  handshake lines (the request line and every request header) no longer carry
  the socket credential, in either form. Records still go to the
  `websockets.client` logger. (OPL-7236)
- A refused event stream or terminal upgrade whose body quotes the request
  back no longer repeats the credential: `token` values and `mandala.auth.`
  entries in the refusal text are blanked before they reach an error message.
  (OPL-7236)

### Added

- `OutcomeUnknownError`, a `MandalaError` raised when the platform accepted a
  call that this SDK was asked to wait for but named nothing to wait on. It
  carries the answer as `ack` and the call's `idempotency_key`.
- `LifecycleAck.accepted`: `True` when the platform answered `202`, the call
  accepted and still running at the answer, so a caller of
  `restore(..., wait=False)` knows to wait on `operation_id`. Defaults to
  `False`, so existing constructions are unchanged. The `operation_id`
  documentation no longer says the operation has always already succeeded.
- `VncConnect.subprotocol_auth`: whether this computer's sockets (`url`,
  `view_url`, `terminal_url`, `events_url`) also accept their credential in a
  `Sec-WebSocket-Protocol` entry instead of the URL. `False` when the platform
  does not send it, and for anything but a literal `true`.
- `computer.input_batch(actions, screenshot=...)` (and the same on
  `AsyncComputer`): the batch answers with the screen after it as
  `result.screenshot` (a `ScreenshotInfo`: bytes, media type, and the capture
  it was cut from), so a loop that acts and then looks makes one request
  instead of two. `True` takes a full-size PNG 700 ms after the last action; a
  mapping takes `settle_ms` (0 to 5000) and the shape options `screenshot()`
  takes (`width`, `scale`, `format`, `quality`; not `region`), checked before
  anything is sent. A batch that stops part-way carries its picture on
  `InputBatchError.result.screenshot`, and a picture that could not be taken
  or read is `result.screenshot_error` beside a batch that still ran: a bad
  picture never costs the batch's own result. The call costs the
  rate limit what a batch and a screenshot cost apart. On a macOS computer only
  the full-size PNG is available. New type `InputBatchScreenshot`.

## [0.32.0] - 2026-12-11

### Added

- `client.account.policy()` and `client.account.update_policy(...)` (and the
  same on `AsyncClient`): the account's policy switches (`disable_agent`,
  `disable_snapshot_schedules`, `require_mfa`), with `locked_by_operator` and
  `pending`, the switches the hosts have not all confirmed yet. Any role can
  read them; changing them is for owners with an account-wide credential.
  `update_policy()` sends only the switches named, each a real `bool`, and
  refuses a call that names none before anything is sent. A refusal keeps its
  class and carries the platform's `code`: `POLICY_LOCKED` (a switch Mandala
  set) or `MFA_NOT_ENROLLED`. An answer that cannot be read is refused rather
  than guessed. New frozen model `AccountPolicy`. Both routes were listed as
  not wrapped yet; they are now.
- `trial_unavailable(err)`: whether a free trial's create, start or restart
  was refused before it was sent anywhere (a 503 `UnavailableError` with
  `code` `TRIAL_FULL` or `TRIAL_UNAVAILABLE`, a string `error`, no
  `operation_id`, not reached through a redirect), so nothing happened and
  nothing was used up. The TypeScript SDK's `trialUnavailable` has the same
  rules.

### Changed

- The secret limits no longer describe the 1000 as a lifetime limit.
  `SecretLimits.created_per_account`, `secrets.create()`,
  `workspaces.delete()` and the README now say what the platform does: the
  1000 counts deleted secrets still kept. A deleted secret nothing uses frees
  its place at once; one a computer, credential gateway or egress proxy still
  uses keeps counting until nothing uses it.
- Guest tokens: `guest_token_setting()`, `GuestTokenSetting` and a README
  section say that a guest token may not run a command (`exec`), send input,
  or write a file or an upload (a 403 `PermissionDeniedError`; use an API key
  for those), and that it ends early when an API key or connected app that
  could reach the computer is revoked or the key expires, with no new one
  issued there for ten minutes after.
- Webhook deliveries: `webhooks.deliveries()`, `WebhookDelivery.state` and
  `last_error`, `webhooks.test()` and the README now say that finished
  deliveries are kept at most the newest 200 in each finished state as well as
  seven days (a pruned `before` is a 400: start again from the newest page),
  that a full queue (10,000 unfinished deliveries) drops a stretch of events as
  one `dropped` delivery whose `last_error` is `queue full` or
  `queue full: N events dropped`, and that a test sent to a full queue comes
  back already `dropped`.
- Error codes documented on `PermissionDeniedError`, `ConflictError` and in the
  README: `MACOS_PLAN_REQUIRED` (403, final until the plan changes),
  `store_not_encrypted` (409: nothing was done, a later retry may work),
  `MFA_REQUIRED` (403 with `reason` `revoked`, cleared by setting up
  two-factor authentication), `AGENT_DISABLED_BY_POLICY` and
  `SNAPSHOT_SCHEDULES_DISABLED_BY_POLICY` (403, `unsupported`).
- The 0.30.0 entry for `Computer.disk_encrypted` described encrypted storage
  as something an account can require, refused on restore and move too. It is
  a platform-wide rule, refused only on create, clone and build; the entry is
  corrected.

## [0.31.0] - 2026-12-10

### Added

- `client.account.closure()` and `client.account.cancel_closure()` (and the
  same on `AsyncClient`): whether an owner has asked for the account to be
  closed and when it will be deleted (`status`, `requested_at`,
  `requested_by`, `purge_at`, `cancellable`), and the cancellation, whose
  answer adds `renewal`: what became of the subscription's renewal. Owners
  only, with an account-wide credential. The refusals keep their classes and
  carry the platform's `code`: `NotFoundError` with
  `ACCOUNT_CLOSURE_DISABLED` or `ACCOUNT_CLOSURE_NOT_REQUESTED`,
  `ConflictError` with `ACCOUNT_CLOSURE_IN_PROGRESS`, and `UnavailableError`
  when the cancellation could not be recorded. An answer that cannot be read
  is refused rather than guessed, and the cancel is never sent twice. There is
  no call that asks for a closure: an owner does that in the dashboard. New
  frozen models `AccountClosure` and `AccountClosureCancelled`.
- `mandala-py closure get` and `mandala-py closure cancel`: the same two calls
  from the CLI. The cancel says what it did, with the renewal outcome in
  words; `--json` prints the platform's record.

### Changed

- The audit log's descriptions (README and doc strings) now cover what the
  platform has added to the log: an account closure being requested,
  cancelled or started (`account.closure_requested`,
  `account.closure_cancelled`, `account.closure_started`), and artifacts and
  retained results the platform removed early from a full store
  (`result.evicted`). They also say that an entry the platform wrote on its
  own has a `system` actor and names no person. No behaviour change.

## [0.30.0] - 2026-12-10

### Added

- `client.account.audit_log` (and the same on `AsyncClient`): the account's
  audit log, for owners with an account-wide credential. `list()` reads one
  page, newest first, filtered by `since`/`until` (or `from_`/`to`), `actor`,
  `action` (exact or a `.*` prefix) and `target`, with `limit` (1 to 200) and
  `cursor` paging; each page says whether the platform knows entries are
  missing (`complete`, `gaps`) and how long entries are kept. `export()`
  answers the same entries as CSV or JSON Lines, up to 10,000 per call, with
  `next_cursor` and `complete` read from the response headers. Arguments are
  checked before anything is sent, and a page whose documented fields cannot
  be read is refused rather than guessed. New models `AuditEntry`,
  `AuditActor`, `AuditGap`, `AuditLogPage` and `AuditLogExport`.
- The surface tables list the account policy read and write
  (`GET` and `PATCH /account/policy`) and its `require_mfa` switch. Neither is wrapped yet; send them
  directly until a release does.
- `Computer.disk_encrypted`: whether the computer's disk is on encrypted
  storage. `True` or `False` as the platform reports it, and `None` when it
  could not say (the computer's host was not reachable, or an older platform).
  The platform makes new computers only on hosts verified as encrypting
  their storage; a create, clone or build that cannot meet that is refused
  with `code` `store_not_encrypted` (corrected in [Unreleased]: this entry
  first described it as an account setting that also covered restore and
  move).

## [0.29.0] - 2026-12-08

### Added

- `suspend_not_started(err)` says whether a refused `suspend()` (a 400, 409
  or 503) carried `suspend_outcome: "not_started"`: this call paused or saved
  nothing, and the same keyed call may be sent again later. It does not say
  the computer is running (one already suspended keeps its session), so
  whatever it says, read the computer before `stop()`, which discards a saved
  session.

### Fixed

- `is_transient()` answers `True` for `set_clipboard()`'s 503 with `reason`
  `contention`, which the platform says clears in about a second and is safe
  to send again with the same text after `retry_after`. Other 503s to a
  change, including the same answer to a synchronous command, are unchanged.
- `suspend()` no longer says every `ConflictError` clears on its own: only
  `reason` `contention` does; `unsupported` needs a stop and a start, and a
  409 with no reason is unclassified. It now documents the 503 refused for
  lack of disk space to save the session.
- `CreditLot.kind` documents `trial_grant`, the kind of a trial's AI credit
  grant.

## [0.28.1] - 2026-12-07

### Fixed

- CLI: `mandala-py` masks `MANDALA_API_KEY`, `MANDALA_MODEL_KEY` and the key
  a command sends (from a saved profile too) as `[REDACTED]` in everything it
  prints, text and `--json`: usage errors, its own refusals before any
  request, the platform's error text, and values from responses such as a
  computer's name. Before, only some commands masked, and only their errors.
- CLI: `ssh-access COMPUTER on|off`, `move`, an `scp` upload, `ssh --setup`,
  `terminal`, `ssh COMPUTER`, and `browser-proxy` / `egress-proxy` `set` and
  `clear` refuse to match a
  computer by name when the fleet listing is incomplete (`incomplete_listing`),
  as `agent schedules create` and `guest-token on|off` already did; pass the
  computer's id. Reads still match names in an incomplete listing.

## [0.28.0] - 2026-12-07

### Added

- CLI: `mandala-py agent schedules create|list|get|update|pause|resume|delete`
  over `client.agent_schedules`. `delete` needs `--yes`; `update` sends only
  the flags given, and `--no-thread` / `--no-name` clear those fields.
- CLI: `mandala-py guest-token COMPUTER [on|off]` reads or switches a
  computer's guest token setting; off says how many tokens it revoked.

## [0.27.0] - 2026-12-05

### Added

- `Computer.guest_token_setting()` and `Computer.set_guest_token_enabled(enabled)`
  (and the `AsyncComputer` mirrors): read whether programs on a computer may
  fetch a guest identity token, and turn that on or off. They answer
  `GuestTokenSetting` (`enabled`, `active_tokens`, `token_url`) and
  `GuestTokenSettingChange`, which adds `revoked`: how many tokens turning it
  off revoked. Both are read strictly: an answer whose `enabled` is not a
  JSON boolean (including `"false"`, `"0"`, `0` or `0.0`) raises
  `MandalaError` rather than reading as off.
- `Computer.half_removed` (and `AsyncComputer.half_removed`): true when the
  computer's deletion stopped partway, beside `is_building` and `build_failed`.

### Documentation

- `Webhook.disabled_reason` names `pre_verification` and
  `reset_unproven_identity`, and `key_revoked` also covers a connected (OAuth)
  app whose grant was revoked because its refresh token was used twice. None of
  the five creator-related reasons clears on its own. `Webhook.enabled` and
  `WebhookDelivery.state` say a subscription is paused, with queued deliveries
  `dropped`, while the person it answers for is suspended.
- `webhooks.create()`, `update()` (to a different `url`, or `enabled=True` on
  a disabled subscription) and `rotate()` raise `PermissionDeniedError`
  ("Verify your email before ...") until the caller's email is verified.
- `AgentSchedule.thread_id`: `None` means each fire starts afresh and keeps no
  thread; a full thread is rolled over to a new one, and the field then names
  it, so read it back rather than caching the id you passed.
- `exec()` and `start_exec()` name the 64 KiB command limit (a 400 before any
  resume) and the 8191-character `cmd.exe` limit on Windows. `start_exec()`
  says a background command keeps the computer awake only for its first hour;
  after that it needs a never-suspend slot (`set_idle_suspend(0)`).
- `RetainedResultEntry.bytes` is the exact stored size, while every retained
  object is charged at least 4 KiB against the byte quotas (`RetainedQuota`).
  The `"capacity"` retained-output reason is shared fairly, so it does not
  always clear by itself for an account holding more than its share.
- `ssh_keys.add()` names the 8127-character limit on a key's `<type> <base64>`
  and the 256-character limit on a security key's application string.

## [0.26.0] - 2026-11-22

### Added

- `client.agent_schedules` (and `AsyncClient.agent_schedules`): background
  agent runs started on a timetable. `create(computer_id, cron, prompt, *,
  timezone, model, max_steps, max_cost_usd, thread_id, name, paused)`, `list`,
  `get`, `update`, `pause`, `resume` and `delete`, answering `AgentSchedule`,
  whose `recent_fires` (`AgentScheduleFire`) say how each fire went and whose
  `paused_reason` says why it is paused. Scheduled runs spend Mandala AI
  credits, so a schedule takes no model key or system prompt.

## [0.25.0] - 2026-11-21

### Added

- `AccountUsage.kept_build_gb`: the nominal GB of the template builds the
  account keeps. They share the disk pool with `configured_disk_gb`, and
  `remaining.configured_disk_gb` does not subtract them, so the room a create
  or disk resize has is `limits.disk_pool_gb - configured_disk_gb -
  kept_build_gb`. `None` while the build history could not be read (a create
  or disk growth can then be refused with a 503), and from a platform that does
  not report it. Read whatever `complete` says.
- `Hello.windows_incomplete` and `Hello.watching_incomplete`: how many
  `windows` or `watching` entries of the opening frame this client could not
  use, `None` when it used them all, and `0` when the field was present but
  not a list. Check `watching_incomplete` before reading `len(hello.watching)`
  as what the host accepted of your nominations.

### Changed

- `upload_file()` waits out a chunk the platform refuses with 429 because
  another chunk for the same computer, or the account's share of the host's
  upload buffers, is in flight: it sleeps for `Retry-After` (5 s when absent,
  at most 30 s), reads the upload's status and resends from the staged offset.
  A status read refused while that chunk is still being written (429, or 409
  with reason `contention`) is waited out the same way; any other status error
  still ends the upload. After 12 such waits in a row it raises the last
  refusal, carrying `upload_id`, as before. Uploading to several computers of
  one account at once no longer ends a transfer on the first refusal.
- The default timeout of `agent_runs.wait()` is now derived from the
  platform's agent run limit, mirrored as `MAX_AGENT_RUN_SECONDS` (3600) and
  checked against the platform, rather than written out; it is still 3900 s.

### Documentation

- `clipboard()`, `set_clipboard()` and `paste()` work on Windows guests,
  through the signed-in account's desktop session, rather than being refused:
  with nobody signed in to the desktop the request answers 409, and a session
  that does not run it in time answers 409 with no `reason`. The `xclip` /
  `wl-clipboard` requirement is for Linux guests. The docstrings and README
  said Windows was refused outright.
- `write_file_chunk()` documents the 429 a chunk gets while another chunk for
  the computer or account is in flight, and what to do about it.
- `Webhook.disabled_reason` documents `"session_revoked"`: the dashboard
  session the subscription was made, retargeted or turned back on from was
  signed out as leaked. Like `"creator_removed"` and `"key_revoked"`, it does
  not come back on its own; an owner or member enables it with an update.

## [0.24.0] - 2026-11-17

### Added

- `ssh_keys.add()` takes `replaces`: the id of your registration of the key
  that the add may replace, or `None` when you hold none (sent as `null`; leave
  it out for an unconditional add, as before). If yours has changed by the
  time the add runs, it is a `ConflictError` whose `code` is
  `registration_changed`, and nothing is replaced.

### Changed

- `mandala-py ssh --setup` and `mandala-py ssh-key add` prove the key is yours
  themselves: they sign a challenge with `ssh-keygen -Y sign` (through
  ssh-agent, or the private key beside the `.pub`) and add the key `proven`,
  so it also reaches a computer by its name. When signing is not possible the
  key is added `unproven`, as before, with the reason on stderr; what
  `ssh-keygen` says (a security key asking to be touched) shows as it says it.
  A passphrase is asked for on the terminal even where a display is set:
  the challenge is signed from a private temporary file, not standard input.
  Only a registration challenge is signed: one naming any signature namespace
  but `ssh-key-registration@mandala.computer`, or not shaped like `sshkc-`
  and 64 lowercase hex digits, is refused (`unexpected_challenge`) before
  `ssh-keygen` runs, so an endpoint cannot collect a signature usable
  elsewhere.
  `--setup` leaves a key you already hold as it is, and says how to prove an
  unproven one. `ssh-key add` proves an unproven key this account's API key
  added, which binds it to the API key it runs with; a key you hold that
  reaches other accounts (or is bound to another one) is never signed from
  here, so that add stays the duplicate refusal it was, and an unproven one is
  pointed at the dashboard. Ctrl-C
  while `ssh-keygen` runs ends the command with nothing added. `--no-proof` on
  either skips signing. A conflict
  on an add that carried no proof now says, on stderr, that a signed add
  replaces somebody else's unproven registration.
  The signed add names the registration the CLI saw (`replaces`), so a
  registration of the same key made meanwhile, say through another of your
  accounts, is not replaced. `ssh-key add` (with a signature it made or one
  given with `--signature-file`) then lists your keys again, says on stderr
  what the key is registered as now, and exits non-zero without retrying.
  `--setup` treats the key it now finds as one it already held: kept as it
  is, used when this account accepts it, refused when it is bound to another
  account. Against a platform that does not know `replaces` yet, the add
  behaves as before.

## [0.23.0] - 2026-11-11

### Added

- macOS computers, available on request. `AccountQuota.capabilities` gains
  `macos`: `True` only when this account may create macOS computers. Against a
  platform that does not send it, it reads `False`. A computer's or template's
  `os` can now be `macos` as well as `linux` and `windows`.
- Proving an SSH key is yours. `ssh_keys.challenge()` returns an
  `SshKeyChallenge` to sign with the key's private half, and `ssh_keys.add()`
  takes `challenge=` and `signature=` (both or neither; one alone is a
  `ValueError` before anything is sent). `SshKey.possession` says whether a key
  is `"proven"`, `"unproven"` (connects to a computer named by its id only) or
  `"legacy"`; `None` from a platform that does not send it. The CLI gains
  `ssh-key challenge` and `ssh-key add --challenge ... --signature-file FILE`,
  and says so on stderr when a key it added is unproven.
- `builds.cancel(build_id)` stops a running build and returns it as it stands.
  It is the way out of the `429` a second build gets while one is running.
- `Computer.results()` and `Computer.artifacts()` (and the async computer's)
  list a computer's published, unexpired retained results and artifacts with
  the computer's and the account's quota usage (`RetainedResultListing`,
  `ArtifactListing`, `RetainedUsage`, `RetainedQuota`). A listing with one row
  this version cannot read is refused whole.
- `webhooks.deliveries()` takes `before=`, `limit=` (1 to 100) and `state=`, to
  page back past the newest hundred and to find `exhausted` or `dropped`
  deliveries. The CLI's `webhooks deliveries` takes `--before`, `--limit` and
  `--state`.
- `Webhook.last_error` (a `WebhookLastError`: `at`, `status`, `error`,
  `delivery`) and `Webhook.created_by`, on `WebhookCreated` too. `None` from a
  platform that does not send them. `disabled_reason` is documented with
  `creator_removed` and `key_revoked`.
- `Computer.host_paused` (a `HostPaused`: `reason`, `since`) is set while a
  running computer is held paused by its host to recover disk space, and
  `Computer.egress_proxy_last_error` (an `EgressProxyLastError`: `reason`, `at`,
  `count`) says why proxied connections are failing. Both are `None` otherwise.
- `ExecResult.retained_output_reason` and `APIError.retained_output_reason` read
  `X-GC-Retained-Output-Reason`: `"computer_quota"` or `"account_quota"` (clears
  only when retained objects expire or are deleted) or `"capacity"` (clears by
  itself), beside `retained_output == "unavailable"`.
- `APIError.computer_id`: on a `409 idempotency_in_progress` to a keyed create
  or clone, the computer that call has already made.

### Changed

- `api_keys.revoke()` returns an `ApiKeyRevoked` instead of `None`. Its
  `webhooks` lists the webhook subscriptions made through the revoked key, which
  the revoke leaves delivering; `None` when the answer does not say, which is
  not the same as none. The CLI's `api-keys revoke` names each one still
  delivering on stderr, and its `--json` gains `webhooks`.
- The reason word `unsupported_on_macos` is final to `is_transient()`, read
  before a `code` that would otherwise clear. The `STORAGE_OVER_PLAN` (402) and
  `MACOS_LICENCE_REQUIRED` (403) codes are documented.

### Fixed

- A keyed create or clone (`computers.create`, `launch`, `Computer.clone`,
  `snapshots.clone`, sync and async) resent after its answer was lost is no
  longer refused with "expected a computer". When the platform answers such a
  resend, or a call whose answer was too large to keep, with the call's
  operation, the SDK reads the computer the operation names and returns it.
  When the operation names no computer yet, the `MandalaError` names the
  operation to read. Either way, and when reading the computer the operation
  names fails (a timeout, a `5xx`, a `404`), the error keeps its class and
  carries the call's `idempotency_key` (for `launch`, the one it made), so
  resending under it replays the same call rather than building a second
  computer; a failed read's message names the computer and the operation.

- OpenAI Agents SDK sessions passed directly through `SandboxRunConfig(session=...)`
  now prepare their workspace before the first tool call. A newly created or
  rebuilt computer previously appeared ready before its manifest or snapshot
  was applied, causing commands to use the wrong directory and later snapshot
  saves to fail.
- Injected sessions that will keep or restore workspace contents now refuse
  capability manifest changes while not ready and running, rather than silently
  omit new files from capabilities such as `Skills`. This includes idle-suspended
  sessions. Call `await session.start()` before injecting the session with those
  capabilities so the SDK can apply its normal live-session manifest update.

## [0.22.0] - 2026-11-01

### Added

- Pay as you go. An account without a subscription can pay for computers from
  prepaid credits, by the second while they run. `client.credits.read()` now
  says how the account is billed, in `billing_mode` (`"subscription"`,
  `"trial"`, `"payg"` or `"none"`; an open set). On `"payg"` it also says what
  the account's computers cost an hour now (`burn_micros_per_hour`) and how
  many seconds the balance lasts at that rate (`runway_seconds`, `0` once it
  has run out). Against a platform that does not send these fields, all three
  read `None`. The credit journal's `kind` gains `"compute"`: one host's share
  of one day of pay-as-you-go computers.
- `InsufficientBalanceError`, a `PlanLimitError` raised for a 402 whose `code`
  is `INSUFFICIENT_BALANCE`. It means a pay-as-you-go account's balance is too
  low to start this: a create, start, restart, restore, resume, clone or
  build. `projected_micros` and `required_micros` carry the balance and what
  starting needed. `mandala-py --json` reports it as `insufficient_balance`.
  Code that catches `PlanLimitError` still catches it.
- `input_batch` takes the platform's `wait_for` check, on both clients:
  `{"type": "wait_for", "until": "screen_changed" | "screen_stable" |
  "window_title", ...}`, with `timeout_ms`, `region`, `stable_ms` and `contains`.
  It was refused with `ValueError` before. A malformed check still is, before
  anything is sent. A check that is not met raises `InputBatchError` with status
  400, which is not final. `InputWaitFor` and `WaitForRegion` type it, and
  `InputBatchActionResult.waited_ms` says how long a passed check waited; one
  that is not a count raises `MandalaError`, as `mechanism` does.
- `ExecResult.retained_output` and `APIError.retained_output` read
  `X-GC-Retained-Output`: `"unavailable"` when `retain_output` was asked for and
  no retained result was published, on a success or a failure. `None` otherwise,
  and `result_id` is unchanged.
- `mandala-py browser-proxy set --wait` and `clear --wait` judge every read by one
  rule. Only an explicit `running_ram_mb` of 0 on a stopped or suspended computer
  counts as stored for its next start. An unknown or admitted start is watched,
  for up to 180 seconds, and running out of time on it is a `timeout` failure,
  where an unknown one used to be reported as stored. Each read is bounded by that
  deadline and retried like the SDK's waits, honouring a 429's `Retry-After`.
- `mandala-py api-keys create` takes `--expires-in HOURS`, `--expires-at TIME`
  and `--computer ID`, as `mandala` does, and `api-keys list` gains `EXPIRES` and
  `COMPUTERS` columns, after the existing ones.

### Fixed

- On an API key that expires, `events()` retried for ever and `wait_for()` waited
  out its whole timeout, blaming the host. Such a key never gets a computer's
  `vnc`, so both now raise `MandalaError` at once, saying a key with no expiry is
  needed. The stream asks `GET whoami` once when an answer has no `vnc`; a read
  that fails leaves the old behaviour, and any other key still waits out an
  unreachable host. `mandala-py terminal` says the same.

### Documentation

- The README covers end times, key limits, pay as you go billing fields,
  `InsufficientBalanceError`, trial `code`s, a suspended account's webhooks, `gap`
  deliveries and usable credential gateway secret values. A funded run needs
  $0.02 available, not $0.25; `max_cost_usd`'s floor of $0.25 is unchanged.
  Corrected: earlier chat messages are given to the model, `agent_runs.cancel`
  leaves a funded call in flight to finish, `write_file`'s default writes directly
  to the path, and the plans that may pin a computer are Studio and Swarm.

### Changed

- `agent_runs.wait()` now wait 65 minutes by default, up from 30, so a default wait
  sees even a full-length run end. A run may last 60 minutes.

## [0.21.0] - 2026-10-30

### Added

- A sandbox client for the OpenAI Agents SDK, `mandala_computer.openai_agents`
  (`pip install 'mandala-computer[openai-agents]'`, openai-agents 0.24).
  `MandalaSandboxClient` goes in `SandboxRunConfig(client=...)` and runs each
  sandbox session on its own computer: commands as `root` in the workspace
  root, files through the file API, workspace snapshots as a tar of the
  workspace, exposed ports through public URLs. `MandalaSandboxClientOptions`
  takes `size` (or `template`, `cpu`, `ram_mb`, `disk_gb`), `name`,
  `workspace_id`, `ends_in_hours` (24 by default, `None` for none),
  `on_shutdown` (`"delete"` by default, as with the SDK's other backends,
  deleting only after the last confirmed save, so files background processes
  write after it are lost; `"stop"` or `"suspend"` for runs you mean to
  resume),
  `exposed_ports`, `public_url_access` and `launch_timeout_s`. A saved run
  state resumes onto the same computer when it still exists (starting it if
  stopped or suspended) and onto a new one restored from the snapshot when it
  does not. The API key stays on the client, never in options or saved state.
  Snapshots are saved only in a form a restore accepts (hard links as files,
  absolute in-workspace symlinks made relative); a symlink out of the workspace
  fails the persist. With a snapshot store configured, the computer is deleted
  at shutdown only when a confirmed save covers everything the session did,
  and stopped otherwise. While a computer exists its disk is the truth: a
  resume onto it never restores a snapshot over the disk, and a snapshot only
  rebuilds a computer that is gone (a rebuild whose restore fails deletes the
  new computer and leaves the snapshot untouched). A
  computer without a `name` is named `agents-<session>`, and a create or a
  command start abandoned by cancellation is cleaned up once it answers.
  PTY sessions, users other than `root`, manifest users and groups, mounts and
  host-path grants are refused with the SDK's `ConfigurationError`. Importing
  `mandala_computer` does not import the Agents SDK.
- Computer end times. `computers.create(...)` and `computers.launch(...)` take
  `ends_at=` (an aware `datetime` or an RFC 3339 string with a time zone, 10
  minutes to 366 days ahead) or `ends_in_hours=` (hours from now, fractions
  allowed), on both clients. At that moment the host stops the computer, as
  `stop()` would, keeping its disk; it happens once and is then cleared.
  `Computer.set_end_time(ends_at)` / `set_end_time(ends_in_hours=…)` sets or
  moves it on an existing computer, and `set_end_time(None)` clears it.
  `Computer.ends_at` reads it back (`None` when there is none). Sending both
  forms, a naive `datetime`, a time without a zone or on a date that does not
  exist, or hours that are not a positive number of at most 8784 (366 days)
  raises `ValueError` before any request. A host that cannot
  keep end times answers `ConflictError` with reason `unsupported`. An answer
  that does not carry the end time asked for (none, a different or unreadable
  one, or one still there after a clear, as from a server too old to know end
  times) raises `MandalaError` naming the computer; the computer is not
  stopped or deleted. A `launch` resent under its idempotency key after the
  end time has passed finds the computer stopped with no end time and raises
  rather than starting it again. More generally, `launch` with an end time
  never starts a computer it finds stopped or suspended: it raises, naming it,
  and `start()` is yours to call. Relative times
  (`ends_in_hours`, `expires_in_hours`) are checked against the server's clock
  (its `Date` header), so a client clock set wrong does not fail them. A
  replayed answer to a call resent under the same idempotency key was measured
  from the first call, whenever that was sent: its `ends_in_hours` end time is
  only confirmed to be no later than hours from now.
- Expiring and computer-limited API keys. `api_keys.create(...)` takes
  `expires_at=` or `expires_in_hours=` (at most 366 days / 8784 hours) and
  `computer_ids=[...]` (1 to 50 computers the key is confined to). `ApiKey` and
  `ApiKeyCreated`, and whoami's `key`, carry `expires_at` and `computer_ids`
  (`None` when the key has no such limit). An expired key is refused with
  `AuthenticationError` (`API key expired`). A bare string or an empty list for
  `computer_ids`, an `expires_at` on a date that does not exist, or
  `expires_in_hours` above 8784 raises `ValueError` before any request. A mint whose answer
  does not confirm the limits asked for (no expiry or a later one, no
  confinement or a wider one) is revoked and never returned: `create` raises
  `MandalaError` naming the key id and whether the revoke succeeded. The revoke
  has its own time limit and, on the async client, finishes even when the call
  is cancelled (by asyncio or an AnyIO cancel scope), before the cancellation
  is raised.
- Credential gateway `auth_header`. `create_credential_gateway_binding(...)`
  and `client.credential_gateway.create(...)`, on both clients, take
  `auth_header="x-api-key"` to have the platform send the secret as
  `x-api-key: <secret>` rather than `Authorization: Bearer <secret>`, which is
  what an Anthropic key needs; Claude Code inside the computer then runs with
  `ANTHROPIC_BASE_URL=<base_url>` and `ANTHROPIC_API_KEY=mandala-placeholder`.
  Left out (or `None`), nothing is sent and the default stays
  `"authorization"`; any other value raises `ValueError` before any request.
  `CredentialGatewayBinding.auth_header` reads `"authorization"` from a
  platform that does not report it. The documented gateway limits are now a
  7 MiB request, a 64 MiB answer and 10 minutes per call, with streamed
  answers.

## [0.20.0] - 2026-10-29

### Added

- Credential gateway bindings. `client.credential_gateway.list(computer_id)`,
  `.create(computer_id, secret_id=…, origin=…, path_prefix=…, methods=[…])`
  and `.delete(computer_id, binding_id)`, with the same three on `Computer`
  and `AsyncComputer` (`credential_gateway_bindings()`,
  `create_credential_gateway_binding(...)`,
  `delete_credential_gateway_binding(binding_id)`), on both clients. A binding
  lets code inside a computer call one HTTPS API with a secret the computer
  never holds: it calls the binding's `base_url` with its `placeholder` as the
  Bearer token, and the platform sends the secret instead. Answers are
  `CredentialGatewayBinding`, decoded strictly: a binding without a usable id,
  origin, path prefix, methods, base URL or placeholder refuses the answer. An
  empty secret id, an origin that is not an exact `https://host`, a path prefix
  that is not canonical, or methods that are not one to six distinct ones of
  `GET`, `HEAD`, `POST`, `PUT`, `PATCH` and `DELETE` raise `ValueError` before
  any request.

### Changed

- `wait_for_desktop` (and so `launch`) probes the desktop session every 0.1
  seconds for its first ten "not yet" answers, then ramps from 0.25 seconds to
  `poll` as before. A computer created with secrets logs its desktop in under a
  second after its guest answers, and the 0.25s-then-0.5s ramp noticed it up to
  half a second late; `launch` with secrets now returns about 0.3 to 0.4
  seconds sooner. A smaller `poll` still caps every sleep.

## [0.19.0] - 2026-10-28

### Added

- `start_agent_run` accepts `max_steps` up to 500 (default 20). Foreground
  `agent`, `agent_once` and `agent_stream` runs keep the ceiling of 100, and the
  SDK still refuses a larger value before the call.
- `time_limit` stop reason. Every agent run has a fixed 60-minute wall-clock
  limit; reaching it ends the run with `stop="time_limit"` and keeps the work
  already done. A background `status` of `completed` only means the loop
  ended: `stop="end_turn"` is the one that means the task finished.
  `AgentRuns.wait` does not raise for it, like the other unfinished stops.

### Changed

- `Computer.stop()` (sync and async) widens finite read/write timeouts to at
  least 95 seconds. The platform now gives a guest up to 45 seconds to shut
  down on its own, so an ordinary stop can take about 83 seconds to answer;
  an older client with a shorter timeout gives up before the answer. Larger or
  disabled timeouts, and connect/pool limits, are unchanged.
- `AgentRuns.wait` documents its 30-minute default as a local waiting budget,
  not the server's run limit; pass a longer `timeout` to wait for a long run.

## [0.18.0] - 2026-10-24

### Added

- `ExecStatus.command_truncated`. A background command that was already
  running when the service on the computer's host restarted now reports its
  `command`, kept to at most the first 1 KiB, and `command_truncated` is
  `True` where it was cut.
- `ExecutionMetadata.output_unavailable`: `execution()` sets it (today to
  `"daemon_restarted"`) on such a command, whose `execution_output()` raises a
  final `ConflictError` with `code == "output_unavailable"`. A present non-text
  value reads `"unknown"` rather than `None`.
- `ExecStatus.output_unavailable`: set (today to `"daemon_restarted"`) when a
  background command's streams are empty because the platform can no longer
  read its output — the command was already running when the service on the
  computer's host restarted. Its status and exit code are still reported.

### Fixed

- `BackgroundCommand.execution_id` reads an empty `execution_id` as `None`
  instead of raising. Any other malformed ID still raises.

## [0.17.2] — 2026-10-22

### Fixed

- Correct public-URL guidance: omitted access is public on paid plans and private
  on trials; private URLs support appropriately scoped account API keys and
  dashboard browser sign-in. Trials cannot request public access.
- Describe runtime, storage and exec usage as resource consumption rather than
  extra subscription charges. AI-credit and model-provider billing is unchanged.

## [0.17.0] — 2026-10-19

### Changed

- **A refusal during a platform update is safe to send again.** While the
  platform is about to restart for an update, the calls that start an agent
  run — `agent()`, `agent_stream()`, `agent_once()`, `start_agent_run()` and
  `agent_runs.start()` — are refused with `UnavailableError` (503),
  `reason == "draining"` and a `retry_after`, before anything starts.
  `is_transient()` now answers `True` for it, whatever the method (it answered
  `False`, as for any 503 on a POST). A client constructed with
  `retries={"idempotent": n}` sends the same call again after the
  `Retry-After`, counted against the same `n` attempts and under the same cap
  on one wait; nothing else these calls meet is resent. Retries stay off by
  default. Sync and async clients both.

### Fixed

- **An error after a followed redirect names the method you sent.** On a
  client of your own that follows redirects, a POST answered `303` arrives as
  a GET, and a `503` on that GET used to report `method == "GET"`, so
  `is_transient()` called it a read and safe to send again — although the
  `303` said the POST had been carried out. The error now carries the first
  hop's method, also when the error body was cut short. Such an error is also
  never treated as the draining refusal: it answered another request than the
  one sent.

## [0.16.0] — 2026-10-18

### Added

- **Agent threads.** `agent()`, `agent_stream()` and `agent_once()` take
  `thread_id=` to continue a kept conversation, `store=False` to keep nothing,
  and `messages=` for a conversation the caller keeps itself (`AgentMessage`),
  checked against the platform's rules before the request is sent.
  `AgentResult.thread_id`, `AgentFailed.thread_id` and `MandalaError.thread_id`
  name the thread a run was kept in. `client.agent_threads.list(computer_id=…,
  limit=…, before=…)`, `.get(thread_id)` and `.delete(thread_id)` read and
  remove them (`AgentThreadPage`, `AgentThreadSummary`, `AgentThread`,
  `AgentThreadTurn`).
- **Background agent runs.** `Computer.start_agent_run(prompt, …)` and
  `client.agent_runs.start(computer_id, prompt, …)` start the agent loop and
  return an `AgentRun` without waiting for it; `client.agent_runs.get`,
  `.list(computer_id=…, status=…, limit=…, before=…)`, `.cancel` and
  `.wait(run, timeout=…, poll=…)` read it back, page through runs, stop one,
  and poll one to `completed`, `failed`, `cancelled` or `interrupted`. Sync and
  async clients both.

## [0.15.0] — 2026-10-18

### Added

- **Public URLs by computer ID.** `client.public_urls.list(computer_id)`,
  `.create(computer_id, port, label=…, access=…)`, `.update(computer_id, url_id,
  port=…, access=…)` and `.delete(computer_id, url_id)` work without fetching a
  computer handle or contacting its host. Both sync and async clients support
  them; list and delete remain usable for computers marked `lost`. Existing
  handle methods and the `PublicUrls` result model are unchanged.
- **`mandala-py scp` uploads past 64 MiB.** A file up to 2 GiB goes to a Linux
  guest through the resumable upload in 4 MiB chunks, as `mandala scp` does,
  and its upload receipt is removed afterwards (`--json` names it as
  `cleanup_upload_id` if that failed). An interrupted upload names its upload
  id; `--upload-id ID` with the unchanged file resumes it.
- **CLI errors carry the platform's `Retry-After`.** `--json` adds
  `retry_after_ms`, and text mode adds a line saying how long the platform
  asked to wait, as the npm CLI reports both. A failed resumable upload's
  `upload_id` is reported the same way.

### Changed

- **A wait ends on a 409 that does not say it clears.** Every `wait_*` helper
  (and `launch`, `operations.wait`, `builds.wait`) used to poll through any 409.
  A permanent `reason` (`unavailable`, `unsupported`, `revoked`, ...) or the
  codes `idempotency_outcome_unknown` and `template_image_preparing` now end
  the wait with that error at once; `contention`, `starting`,
  `idempotency_in_progress` and `WORKSPACE_MOVING` keep it polling. A 409 with
  no word (or a word this version does not know) ends the wait, except in
  `wait_for_desktop`, whose probe answers exactly that while no desktop session
  exists yet. `wait_for_guest` reads a probe's `unavailable` against a fresh
  read of the computer, and ends only when it is stopped with nothing held.
- **A retry that will not fit raises the platform's answer.** With
  `retries={"idempotent": n}`, a `Retry-After` past the caller's budget now
  raises the original error (an `UnavailableError` with its `retry_after`)
  rather than a `RequestTimeoutError`, and without a budget one retry waits at
  most 60 seconds instead of as long as the header asked.
- **A build event stream's refusal frame is typed.** An `error` frame with a
  status (such as a `401` with `reason: "revoked"` when the key is revoked
  mid-stream) raises the class that status maps to, with `reason` and
  `request_id`, and no longer tells a refused caller to read `builds.progress`.
- **`mandala-py terminal` on a suspended computer** says to start it, not to
  stop and start it: the terminal route does not resume a computer. A `503`
  with `reason: "contention"` (another terminal being set up) is opened again a
  few times, and any other refusal prints the platform's sentence with its
  status, code and request id.
- **Stricter decoding.** A snapshot, build or size row without an id, a
  directory entry, usage row or build step that is not an object, and a webhook
  `computers` filter that is not a list of ids now fail the read instead of
  decoding to an empty id or being dropped.
- **Create-time secret bindings refuse `revision_id`.** A new computer always
  binds each secret's latest revision and the platform refuses one there, so
  `create`/`launch` raise `ValueError` before sending; `set_secrets` still
  takes it.
- **Webhook descriptions are counted in UTF-16 units**, as the platform counts
  them, so an emoji counts two toward the 200 limit.

- Clarify the browser URL policy's advertised disconnect protection for
  temporary contexts on supported remote Linux computers, including guardian
  loss and browser-connection loss for public HTTP(S) destinations. Document
  the remaining proxy, local-network, restart, page/session detach and cleanup
  limits. This is a documentation correction; protection depends on the
  deployed backend.

## [0.14.0] — 2026-10-16

### Added

- **Resumable uploads.** On a Linux computer with Python 3,
  `computer.upload_file(path, source, size=…)` uploads a file of up to 2 GiB
  from a seekable binary source in 4 MiB chunks, and publishes it atomically
  when the last chunk lands; `overwrite=False` refuses an occupied destination.
  The sync and async clients have the same methods (async reads run in a worker
  thread). A failed upload carries `upload_id` on the exception: pass it back
  as `upload_id` with the unchanged source and the upload resumes from the
  offset the computer reports. A supplied ID must already exist — a missing one
  is a 404, never a silent restart. `write_file_chunk` (at most 8 MiB),
  `file_upload` and `cancel_file_upload` expose the protocol directly. Staging
  and completion receipts use guest disk until cancelled and do not expire. A
  host without the endpoint refuses it rather than falling back to a truncating
  write, and `write_file` stays capped at 64 MiB.

## [0.13.1] — 2026-10-16

### Security

- **Dependency floors move past published advisories.** `anyio` is now a
  declared dependency at 4.14.2 or later (it was imported directly but arrived
  only through `httpx`, which permits releases with a TLS host-name encoding
  flaw that could allow certificate spoofing, and a process-pool hang), and the
  `anthropic` extra needs `pydantic` 2.4 or later (regular expression denial of
  service). A fresh install already resolved past both; this stops an existing
  environment keeping the affected versions. CI now audits both the newest versions
  and the minimum direct-dependency versions the package permits, daily.

## [0.13.0] — 2026-10-13

### Added

- **Public URLs.** On a computer, `public_urls()`, `create_public_url(port,
  label=None, access=None)`, `update_public_url(url_id, port=None,
  access=None)` and `delete_public_url(url_id)` serve a port inside it at
  `https://<label>.<base_domain>`, where `base_domain` comes from the listing
  (`PublicUrls.base_domain`). A URL is public, or private (opened only with one
  of the account's API keys). They answer the new `PublicUrl` and `PublicUrls`,
  read strictly: a malformed answer raises `MandalaError` rather than being
  guessed at. A deleted URL's label stays with the account: no other account
  can ever take it, and the account may use it again unless the platform has
  blocked it. Refusals keep the platform's `code`: `LABEL_TAKEN`,
  `PUBLIC_URL_LIMIT`, `PLAN_REQUIRED`, `PUBLIC_URLS_BLOCKED` (403),
  `PUBLIC_URLS_DISABLED` (a 404 meaning they are not enabled here, not that
  the computer is missing), `WORKSPACE_MOVING` and the daily `RATE_LIMITED`.
  The async client has the same methods.

- **`move_to_workspace(workspace_id)`** on a computer, sync and async (OPL-5932):
  `PUT /computers/{id}/workspace` with a workspace id, or `None` to unassign it.
  It needs an account-wide member or owner credential and a stopped computer
  with no saved session, snapshots, secret bindings or proxy credentials, and
  it does no cleanup. **`mandala-py move COMPUTER --workspace ID|unassigned`**
  does the same from the CLI; it cannot be combined with the resize options.

- **`WorkspaceMember.seat_suspended`** (OPL-5919): `True` for an accepted member
  waiting for a plan seat, `None` when an older server leaves it out, and a
  non-boolean value raises `MandalaError`. It is independent of `suspended`, the
  global sign-in suspension. `mandala-py workspaces members` prints it in a new
  `WAITING FOR SEAT` column (`yes`, `no` or `-`).

- **`Schedule`**, what `schedule()`, `set_schedule()` and `clear_schedule()`
  now return (see Changed).

- **The platform's error `code` in CLI errors, as `api_code`.** `mandala-py
  --json` failures carry it as `api_code` beside the CLI's own `code`, as
  `mandala` does, so two refusals with one status, such as `LABEL_TAKEN` and
  `PUBLIC_URL_LIMIT`, can be told apart without reading the sentence. Without
  `--json`, a refusal from the platform ends its line with `(HTTP <status>,
  <code>)`, or `(HTTP <status>)` when there is no code.

### Changed

- **A 409 the platform did not classify is final: `is_transient()` answers
  `False`.** The platform documents a 409 without a `reason` as unclassified,
  and a client treating 409 as uniformly transient loops forever on the
  refusals that are decisions: a public URL label that is taken
  (`LABEL_TAKEN`), a computer at its public URL limit (`PUBLIC_URL_LIMIT`), a
  webhook past the subscription cap, a test of a disabled webhook, an SSH key
  already registered, the SSH key limit, the cap of sixteen background
  commands. A 409 is now transient only with `reason` `contention` or
  `starting`, or with `code` `idempotency_in_progress` or `WORKSPACE_MOVING`
  and no word saying otherwise (`WORKSPACE_MOVING` with `reason:
  "unsupported"` is final). A word this version does not know is no answer, so
  on its own it leaves the 409 final. The TypeScript SDK, the Python SDK and
  the MCP server classify every 409 the same way. Code that relied on the old
  `True` to retry a conflict that does clear, such as a disk still being
  copied, should retry it itself, bounded, after reading the error.

- **`schedule()`, `set_schedule()` and `clear_schedule()` return a
  `Schedule`** (`enabled`, `hour`, `minute`, `tz`, and the answer in `raw`)
  instead of a plain `dict`, sync and async. It is read strictly: an answer
  missing a field, with an `enabled` that is not a boolean, an hour or minute out
  of range, or no timezone raises `MandalaError`. A malformed answer to
  `set_schedule()` leaves `snapshot_schedule` as it was. `clear_schedule()`
  clears `snapshot_schedule` once the platform answers with a JSON object, so
  an object that is not a whole schedule raises with it already `None`, while
  an answer that is not a JSON object raises before anything changes.
  `snapshot_schedule` itself is still the platform's mapping. Code that indexed
  the old `dict` (`schedule()["hour"]`) reads the attributes, or `raw`.

- **Activity and signal pages are read strictly.** `signals()`,
  `activities()`, `activity()` and `activity_results()` raise `MandalaError`
  for a row that is not an object, an event without its `cursor` and `type`,
  an activity without its `activity_id`, a result without its `id`, a signal
  page with an empty `cursor` or a `gap` that is not an object, an activity
  page without its `changes_cursor` or with a `next_cursor` that is neither
  text nor null, and a `more`, `baseline`, `gap`, `count_truncated`,
  `age_truncated` or `has_results` that is not a boolean. They used to drop the
  row and read the flag as `False`.

- **Webhook, webhook delivery and SSH key listings fail on a malformed row.**
  `webhooks.list()`, `webhooks.deliveries()` and `ssh_keys.list()` raise
  `MandalaError` for a row that has no `id`, which used to come back with
  `id == ""`, and for a webhook whose `enabled` is absent or not a boolean, an
  absent one having read as `True`; the error names the row. A single webhook,
  delivery or key is read the same way, sync and async. A row with no usable
  id was a subscription or a key that may be live and could not be named to
  remove it. The TypeScript SDK and the MCP server fail on these rows too.

- **Input coordinates and window geometry are whole pixels, checked before
  sending.** Pointer coordinates were already refused unless they are integers
  (`TypeError`). Now `window_action(..., "move")` takes whole `x` and `y` from
  -32768 to 32767, and `"resize"` a whole `width` and `height` from 1 to 32767;
  anything else is a `ValueError`, sync and async. `input_batch()` still takes
  OpenAI's numbers as they are. The TypeScript SDK and the MCP server check the
  same.

- **The browser toolsets check requests at the browser root** (OPL-5912). The
  URL policy is installed as browser-level interception before the toolset
  opens a page, so requests from a sandboxed `srcdoc` frame that starts before
  the driver attaches, and from its workers, now meet `url_policy` too. This
  supersedes the 0.12.0 limits that left such a frame, and the workers it
  started, outside the hook. Other browser contexts' requests are paused briefly
  while their ownership is established and then continue without this
  toolset's policy. A new failure mode comes with it: when ownership cannot be
  established, or its bounds (8,192 frame and target identities, 128 unresolved
  lookups and 128 targets in one survey) are exhausted, the toolset disposes of
  its own context and ends the session. Requests from another context's
  out-of-process frames, and from the frames inside them, are recognised as
  foreign by reading that frame's tree, rather than failing ownership and
  ending this toolset's session.

- **Abrupt loss of the browser's control connection is documented as a policy
  limit** (OPL-5952). If the DevTools connection breaks, or context disposal
  cannot be confirmed, Chromium can drop interception before destroying the
  context and let a paused request through unapproved. The SDK ends its session
  and ignores late policy results, but cannot prevent that; use guest egress
  controls where containment must survive it.

- `Workspaces.delete()` and `mandala-py workspaces rm` say that a workspace
  still holding active secrets is refused (409, `reason: "unsupported"`) as one
  holding computers is (OPL-5918), and point at `move_to_workspace()` and
  `move --workspace` for the computers.

### Fixed

- **`wait_for_desktop()` no longer stalls on the desktop probe's "no session
  yet" answer** (OPL-5931). That answer is a 409 with no `reason`, and the wait
  treated it as a classified refusal, waiting a whole `poll` interval (or its
  `Retry-After`) each time. It now uses the readiness ramp, 0.25 s doubling up
  to `poll`; classified conflicts keep their conservative delay.

- **Browser connections accept the canonical IPv6 form of the base URL**
  (OPL-5927). The platform names a connection's WebSocket origin the way a
  browser serializes it, with IPv6 hosts compressed; a base URL spelled another
  way no longer makes every grant look as if it pointed elsewhere. The earlier
  spelling is still recognised from older servers.

- **`moves list --computer` and `operations list --computer` take an id-shaped
  reference as that id** (OPL-5976). A value shaped like a computer id (`vm-`
  and twelve lowercase hex digits) is used as given, without a lookup. A
  deleted computer's id is not in the listing, so it was matched against names,
  and a live computer named like that id had its moves or operations listed
  instead.

- **A computer operand shaped like a computer id never falls back to a name**
  (OPL-5980). A value shaped like a computer id (`vm-` and twelve lowercase hex
  digits) that the listing does not hold is read from its own route, and a 404
  there fails the command as `not_found`. The platform lets a computer be named
  like another's id, so a command meant for a deleted computer, `egress-proxy
  clear` or `move --workspace` included, went to a live computer named after
  it. The same read finds a computer the listing omits, which used to be
  refused. Names resolve as before.

## [0.12.0] — 2026-10-11

### Added

- **Drive a browser with Claude's browser toolset.** `mandala_computer.anthropic`
  has `MandalaBrowserToolset` and `AsyncMandalaBrowserToolset`, drivers for
  Anthropic's browser tool runner: an isolated Chromium context on a running
  computer, reached over an authenticated WSS DevTools connection. Navigation
  and every HTTP(S) request, redirects included, are checked against the URL
  policy you give; JavaScript is opt-in and asks for confirmation; nothing is
  replayed after expiry or a disconnect; and closing the toolset disposes the
  context and revokes its grant. Install with
  `pip install 'mandala-computer[anthropic]'`.

- **Files in the browser toolset, opt-in.** `BrowserFilePolicy` allows uploads
  only of files you stage first (`stage_local_file`, `stage_guest_file`,
  `stage_document`), each an immutable `BrowserStagedFile` bound to one
  browser context. It also allows downloads into a bounded Linux guest
  quarantine, each a sealed `BrowserDownload` that gets a readable guest path
  only when your `approve_download` returns `True`. Raw paths and document
  retrieval are refused by default.

- **Browser connections on `Computer`**, sync and async:
  `create_browser_connection()`, `renew_browser_connection()` and
  `revoke_browser_connection()`, with `BrowserConnection` (a revocable DevTools
  capability whose token is a secret). Without a policy a connection keeps the
  ten-minute lease. Pass a `BrowserSessionPolicy` to opt into a renewable
  session: 30-minute leases, renewed automatically by the browser toolsets up
  to a two-hour absolute limit. Its deadlines are on `BrowserSessionLease`.

- **`provider=` on `agent()`, `agent_once()` and `agent_stream()`**, sync and
  async: `"anthropic"` or `"openai"`, typed as `AgentProvider`. Left out, the
  platform infers it from `model`; any other value is refused before sending.
  An OpenAI run uses your own OpenAI key as `model_key`.

- **`input_batch(actions, context=)`**, sync and async: run 1 to 32 OpenAI
  computer actions (`click`, `double_click`, `move`, `drag`, `scroll`,
  `keypress`, `type`, `wait`, `screenshot`) as one request, in OpenAI's own
  vocabulary, typed as `OpenAIComputerAction`; the `openai` package's own
  action objects are taken as they are. The batch's shape is checked before
  anything is sent, unknown fields included. It answers an `InputBatchResult`. A batch refused
  before any action ran raises the ordinary error for its status, except that
  a 503 may mean the batch ran: the platform answers 503 in the same shape
  when the batch was sent and its answer was lost, so never send it again
  blindly. A batch that
  stopped part-way raises `InputBatchError`, whose `result` says how many
  actions completed and which one failed. `is_transient()` answers `False` for
  it, and for a refusal whose answer could not be read, and the SDK never sends
  a batch twice.

- **Run the agent on your account's AI credits**, sync and async. Leave
  `model_key` out of `agent()`, `agent_once()` or `agent_stream()` and the run
  is funded: no `X-Model-Key` is sent, and an eligible account's Mandala AI
  credits pay for the model (Anthropic only, `claude-sonnet-5-5` by default).
  `max_cost_usd=` (0.25 to 20 dollars, checked before sending) caps what the
  run may start spending; it ends with `stop == "max_cost"` at the cap and
  `"credits_exhausted"` when the credits run out part way. `AgentStep` has
  `cost_usd` (the run's total so far) and `credits_remaining_usd`;
  `AgentResult` and `AgentFailed` have `cost_usd`, and `AgentFailed` has
  `top_up_url`. All are `None` on a run with your own key. A figure is only
  ever a finite number the platform sent, never coerced, and only
  `credits_remaining_usd` can be negative. A funded run's model provider
  failure, which the platform reports with the provider's status and its own
  fixed sentence instead of the `model API: ` prefix, does not blame something
  it is not: a 401, 402, 403, 404 or 413 said that way is a plain `APIError`
  rather than `AuthenticationError`, `PermissionDeniedError`, `NotFoundError`,
  `FileTooLargeError` or `ModelProviderError`, and a 429 carries no Mandala
  budget fields.

- **`InsufficientCreditsError`**: the 402 a funded run gets when the account's
  credits cannot cover its first model call. Its `top_up_url` is the billing
  page as an absolute link, resolved against the client's base URL (and so is
  `AgentFailed.top_up_url`). Raised by all three agent entry points, sync and
  async; not a `PlanLimitError`, and `is_transient()` answers `False`.

- **`client.credits.read(before=, limit=)`**, sync and async: the account's AI
  credit ledger as `CreditReport` — balance, available, held and debt in
  micros, `frozen`, the plan's `CreditGrant`, live `CreditLot`s and a page of
  `CreditEntry` journal lines with `next_before` for the next page. Strictly
  decoded: every field is required, micros are safe integers (negative only
  for `available_micros`), timestamps are RFC 3339 UTC, and an unknown `kind`
  is kept as sent.

- `Activity` has `funded` and `cost_usd` on an agent run's summary.

- **Popups are refused without wedging the tab that opened them.** Chromium
  holds a new popup before its first line, and a popup opened by script (or by
  a link with `rel=opener`) shares its opener's renderer. The browser toolsets
  take the popup offline (the opener stays online), stop it starting a worker,
  release it, and close it: the opener carries on, and the popup loads
  nothing.

- **Pages in the browser toolsets cannot start dedicated workers.** In every
  frame the driver attaches to before it runs, cross-site and `about:blank`
  frames included, constructing a `Worker` throws a `SecurityError` before the
  page's own scripts run, for script, `blob:` and `data:` URLs alike, and the
  page carries on without it. A frame that starts running before the driver
  can attach, as Chromium starts a sandboxed `srcdoc` frame, is not covered.
  A worker could not be run under `url_policy`: Chromium fetches the script of
  a worker started by another worker outside any interception, and a worker
  held paused is released, unpoliced, when its page closes or navigates.

- **The browser toolsets run cross-site frames.** Under site isolation a frame
  from another site is its own browser target. Such frames, and the frames
  inside them, run inside their tab and are never closed, since closing one
  would close the whole tab; their requests meet the same `url_policy`. A page
  that tries to start a dedicated worker does not end the session (see the
  entry on workers). Popups and other targets are refused.

- **Downloads follow the frame that started them.** Download ownership follows
  each frame's parent and the session that reported it, as in the TypeScript
  SDK: a frame's new document or removal forgets the frames below it, frames
  are tracked only beneath tracked frames, a frame tree read never undoes a
  newer frame event, and a document back from the back/forward cache has its
  frames read again, its downloads waiting for that briefly. Frames left
  behind do not fill the 256-frame table, so later downloads are not canceled
  for want of room.

- **Browser connections work on Python 3.10.** The platform's timestamps carry
  up to nine fractional digits, which 3.10's `datetime.fromisoformat` rejects;
  `create_browser_connection()` and `renew_browser_connection()` read them on
  every supported version.

- **A renewable browser session rides out a failed renewal.** A renewal that
  fails in passing (a lost connection, a timeout, a 408, 429 or 5xx) is
  retried with backoff, honouring `Retry-After`, until shortly before the lease
  deadline, and an attempt is never started beside one still running. Any
  other refusal, including every 409 whatever its `reason`, ends the session
  at once.

- **A heavy page keeps its browser session.** Browser events past 256 in
  flight, as on a page with hundreds of images each waiting for `url_policy`,
  wait their turn, without holding back the tab's own page loads, its dialogs
  or its frames; only a page that leaves more than 8,192 waiting, or 32 MiB of
  them, ends it.

- **`create_browser_connection()` releases any grant it refuses to hand
  over**, and waits at most ten seconds for that release rather than the
  client's whole timeout. A base URL with an explicit default port
  (`https://host:443`) or an upper-case host is matched as the same origin as
  the grant's.

- In the browser toolsets, `read_page` and `find` with `depth=0` ask for depth
  0; a slow release after `form_input` does not end the session; and an
  `anthropic` without the browser toolset gets the same install hint as the
  rest of `mandala_computer.anthropic`.

### Changed

- A webhook `url` longer than the platform's 2048 characters, counted as it
  counts them, is refused before sending rather than by a 400.

- `AgentResult.stop` documents every stop reason the platform sends:
  `pause_turn`, `credits_exhausted`, `max_cost`, `incomplete` and
  `safety_check` beside `end_turn`, `max_steps`, `rate_limited` and
  `refusal`.

- **`model_key` is optional on the agent methods.** Leaving it out (or passing
  `None`) used to raise `MandalaError`; it now starts a funded run on the
  account's AI credits, where the account is eligible. A blank key is still
  refused before anything is sent, and so is leaving it out when your own
  `http_client` sends `X-Model-Key` by default.

### Fixed

- A 402 answered before an agent stream opened was raised as
  `PlanLimitError`. It is now classified the way a 402 reported on the stream
  or by `agent_once()` is: `InsufficientCreditsError` when it carries
  `top_up_url`, and never the plan.

- `is_transient()` answers `False` for any 429 that ends an agent run after it
  has taken steps, the platform's own included, not only one carrying the
  `model API: ` prefix: the steps are on the desktop, and sending the prompt
  again repeats them.

- **`client.account.read()` reads its `observed_at` on Python 3.10.** The platform
  writes timestamps with up to nine fractional digits, and 3.10's
  `datetime.fromisoformat` reads only three or six, so most quota reports were
  refused there as malformed. Every timestamp the SDK checks is now read the
  same way on every supported Python (OPL-5910).

- **An error whose body is slow to arrive keeps its status.** A 403, 404, 409,
  503 or any other error status whose body read timed out was raised as
  `RequestTimeoutError`. It now raises the status's own class
  (`PermissionDeniedError`, `ConflictError` and so on), with the timeout as its
  cause, and `is_transient()` answers as it does for that status; the
  transport still never replays it on its own. A 409 whose body was cut short,
  by a timeout or an interruption, is not transient, and a keyed call keeps its
  `idempotency_key` on it: the lost body may have said the call's outcome is
  unknown.

## [0.11.0] — 2026-10-08

### Added

- **Drive a computer with Claude's computer toolset.**
  `mandala_computer.anthropic` has `MandalaComputerToolset` and
  `AsyncMandalaComputerToolset`, drivers for Anthropic's
  `computer_toolset_20260801`: pass one as a `tools` entry to
  `client.beta.messages.tool_runner()` and every action the model asks for runs
  on the computer. All 17 actions are served. Screens too large for the model
  are photographed smaller and its points scaled back up. `zoom` is cut from
  the capture it was measured on, and needs a platform that names its
  captures; on an older one it is an error result. Install with
  `pip install 'mandala-computer[anthropic]'`; `mandala_computer` itself does
  not need `anthropic`.

- **Crop the capture you measured**, sync and async. `ScreenshotInfo` has
  `capture`, the name of the capture a live picture was cut from, and
  `capture_size`, that capture's own `(width, height)`. `screenshot()` and
  `screenshot_info()` take `capture=`, and answer from that capture and no
  other; one the platform no longer holds raises `ConflictError` with
  `reason == "stale_capture"`, which `is_transient()` calls permanent. Needs a
  platform that names its captures (OPL-5852); an older one leaves both fields
  `None`.

## [0.10.0] — 2026-10-03

### Added

- **Create a computer in a workspace, and list one workspace's computers, with
  an account-wide key**, sync and async. `computers.create()`, `launch()` and
  `ephemeral()` take `workspace_id`, which also names the create's secrets from
  that workspace's scope; `computers.list()` takes `workspace_id`, a workspace
  id or `"unassigned"` for the computers in none. A workspace the key cannot
  reach raises `NotFoundError`. Needs a platform that accepts `workspace_id` on
  these two routes; an older one creates in no workspace and lists everything.

- **An input action's context carries the page in Chromium**, sync and async.
  `InputContext.dom` is a `PageContext` — the page's URL and title and the
  interactive elements visible in it (`PageElement`: tag, role, name, text,
  `href` on links, and a box in screen pixels to click) — when the focused
  window is Chromium, and `None` otherwise. `InputContext.error` can now be set
  beside `windows`, saying why `dom` is `None` (another window focused,
  Chromium not listening, an older computer image); with `windows` of `None`
  it still means the windows could not be read. `dom` is the last field, with
  a default, so a positional `InputContext(...)` from an earlier release still
  works, and a platform without page context decodes as before.

- **`SshKey.reach` says whether this account accepts a listed key**, sync and
  async: `"everywhere"` (added from the dashboard), `"this_account"` or
  `"another_account"` (added through an API key or connected app on that
  account), relative to the account the API key acts on and never naming
  another. `None` from a platform that does not report it. It is
  keyword-only, after `raw`, so a positional `SshKey(...)` call from an
  earlier release still binds its eighth argument to `raw`.

- **`mandala-py` keyed commands take `--idempotency-key KEY`**: `move`,
  `browser-proxy set` and `clear`, and `egress-proxy set` and `clear` send the
  key given instead of a fresh one, so a command whose answer was lost, and
  whose error named its key, can be sent again under it and is not carried out
  twice, as `mandala`'s can. A key that is not 1 to 255 printable ASCII
  characters without a space is refused before any request
  (`invalid_arguments`). The text-mode line that names a failure's key now
  says, when it names no operation, how to find that operation and how to
  resend under the key; a key of your own is shell-quoted there, and one that
  starts with `-` is written `--idempotency-key=KEY`, so both commands paste
  back into a shell as they read.

### Fixed

- **Waiting for a move can follow the move you started, not a later one**,
  sync and async. `Computer.wait_for_move()` takes a keyword-only `move`, the
  `Move` that `relocate()` returned, and then matches only the row whose
  `started_at` equals that move's. The platform keeps one move row per
  computer, so once a move has finished another caller can start a second and
  replace the row; with `move` that now raises `MandalaError` saying a newer
  move replaced it, instead of returning the newer move's outcome as yours. A
  `move` with no `started_at` raises `MandalaError` before any request.
  `wait_for_move()`, `wait_for_move(600)` and `wait_for_move(600, 5)` behave
  as before. `mandala-py move --wait` passes the move it started. This matches
  `waitForMove(move)` in `mandala-computer` for TypeScript.

- **A setting change resets `operation_id`, and an answer that is not a
  computer is refused rather than wiping the handle**, sync and async.
  `set_idle_suspend()`, `set_browser_proxy()` and `set_egress_proxy()` now
  replace `Computer.operation_id` with what their answer carried, as
  `rename()` and `resize()` already did, so after `start()` and then a setting
  change it is `None` rather than the start's id, which
  `operations.wait(c.operation_id)` would have waited on. `computers.create()`,
  `launch()`, `ephemeral()`, `get()`, `Computer.clone()`, `snapshots.clone()`
  and `refresh()` raise `MandalaError("expected a computer from <METHOD>
  <path>")` for an answer with no `id`, and `computers.list()` raises for a
  row with none, naming the row, instead of returning a computer whose id is
  `""` and whose next call fails with a `ValueError` blaming the caller. A
  `rename()`, `resize()` or setting change answered without a computer reads
  the computer again rather than blanking the handle. The platform does not
  send such answers; this matches `mandala-computer` for TypeScript.

- **`mandala-py` shows an SSH key's reach, and stops before `ssh` when no key
  you hold is accepted here.** `mandala-py ssh-key list` has a REACH column
  (`every account`, `this account`, or `another account (refused here)`) and,
  for a key bound to another account, prints on stderr what to do about it.
  `mandala-py ssh-key rm` of a key this API key cannot remove says so and names
  both causes (a key added from the dashboard, or one bound to another
  account, is removed from the dashboard) instead of the platform's bare
  "ssh key not found"; it is still `not_found` with status 404 and exit 1.
  `mandala-py ssh <computer>` refuses, before running ssh, when every key you
  hold is bound to another account, rather than leaving ssh to fail
  authentication. `--json` output is unchanged. The same as `mandala`.

- **The `operations` docs no longer say dashboard calls record none.** The
  platform records the dashboard's lifecycle calls the same way and lists them
  in `operations.list()`, all but a move. The `Operations` docstring and the
  README now say so.

- **`mandala-py ssh --setup` no longer reports success with a key bound to
  another of your accounts.** It used to see the fingerprint in the listing,
  print "already registered" and switch SSH on, and the gateway then refused the
  key. It now exits 1 with `ssh_key_elsewhere`, leaves SSH as it was, and says
  what to do: remove the key and add it again from the dashboard to use it on
  every account, or pass `--key` with a separate key.

- **`mandala-py secrets set` refuses a value typed where the NAME goes, and no
  `secrets` command repeats one.** `mandala-py secrets set "$GITHUB_TOKEN"`
  used to store the token as the secret's name, where every member who can
  list the scope reads it, and print it back. A NAME that looks like a secret's
  value (a known token prefix, an AWS key id, a UUID, a random-looking run, or
  random base64) is now refused with `invalid_arguments` before the value is
  read and before any request, as the TypeScript CLI refuses it; a real name
  the check misreads goes through with the new `--no-value-check`. `secrets rm`
  no longer quotes such an operand in its not-found error ("no secret with
  that name or id"), and prints only the id when the secret it deleted has a
  name shaped like a value.
- **`mandala-py secrets rm` reads the secret again when its revision moved**
  between the read and the delete, up to three attempts in all, instead of
  failing on the first 409, as the TypeScript CLI does. A retry deletes only
  the secret the first read chose: if the name now resolves to another secret,
  it deletes nothing more and fails with `conflict`.
- **`mandala-py secrets list` prints each secret's revision**, in a REVISION
  column after SCOPE, as it was documented to.
- **Every `mandala-py` command accepts `--json`, and reports `mandala`'s error
  codes.** `webhooks create/get/update/delete/rotate/test`, `secrets rm`,
  `ssh-key rm` and `scp` refused the flag as a usage error. They take it now:
  the webhook verbs that already printed JSON print the same, `webhooks delete`
  prints `{"id", "deleted": true}`, `secrets rm` `{"id", "name", "deleted":
  true}` (no `name` when it looks like a value), `ssh-key rm` `{"id",
  "removed": true}` and `scp` `{"source", "destination", "bytes",
  "confirmed"}`; an upload whose reported count differs from what was sent
  is refused with `invalid_arguments` ("upload was incomplete"), with or
  without `--json`, as `mandala` refuses it, rather than reported as sent. A local credential refusal is reported under its own code
  (`missing_credentials`, `invalid_base_url`, ...) rather than `failed`;
  `terminal --json` is refused with `unsupported_mode` (exit 1) rather than as
  an unknown option, and `ssh --json <computer>` with an `unsupported_mode`
  JSON line (exit 2) rather than plain usage text. An `ssh` usage error is JSON
  whenever `--json` came before the computer, not only with `--setup`.
- **`mandala-py browser-proxy` and `egress-proxy` `set` and `clear` print the
  computer's record with `--json`**, as `mandala` does, without its `vnc`
  desktop URLs, instead of four of its fields. `get --json` still prints the
  setting with the computer's `id` and `name`.

### Changed

- **A request timeout now raises `RequestTimeoutError`, a
  `ConnectionInterruptedError` (as in the TypeScript SDK) that is still a
  `TimeoutError`**, sync and async. A deadline that fires says nothing about
  whether the request went out, so `except ConnectionInterruptedError` written
  to resend under the same `idempotency_key` now sees it; `except TimeoutError`
  and `except ConnectionError` both still catch it, `is_transient()` still
  answers `False`, and a keyed call's timeout still carries its key. A
  `wait_*` helper that gives up still raises a plain `TimeoutError`. Under
  `--json`, `mandala-py` reports a request timeout with the code
  `connection_interrupted` rather than `timeout`, as `mandala` does.

- **The README says what `mandala-py` exits with on a failure: 1, or 2 for a
  usage error** (a command line the parser refuses: an unknown command or
  option, a missing or extra argument, or an option value of the wrong type or
  outside its choices) and for `ssh --json`. It said only "nonzero". The npm
  `mandala` CLI now exits 2 for the same mistakes, as `mandala-py` already did.
  Documentation only.

- **The SSH documentation says what the platform does**, sync and async.
  `ssh_keys.remove()` said a session already open with the removed key goes
  on until it disconnects; the platform closes it once each computer receives
  the new key list, within moments. `set_ssh_access()` and
  `SshAccess.key_count` said every owner's and member's key logs in; keys bound
  to another account and the keys of a member whose seat is suspended do not,
  and viewers' keys never do. `ssh_access()` said it is answered without
  waiting on the computer's host; it asks the host (after retrying any pending
  key push), so it can take a few seconds, though an unreachable host does not
  fail it. Documentation only.

- **Deleting a workspace is documented as the platform does it: only an
  empty one.** `workspaces.delete()`, `WorkspaceDeleted`, the README and
  `mandala-py workspaces rm`'s help and confirmation said a deleted
  workspace's computers were kept. The platform refuses to delete a workspace
  that still holds computers, with `ConflictError` (409) saying how many, and
  deletes and revokes nothing; when it cannot confirm the workspace is empty it
  answers `UnavailableError` (503), also with nothing deleted. Documentation
  only.

- **The `ssh_keys` documentation says a key added through the API is bound to
  its credential**, sync and async. A key registered with
  `client.ssh_keys.add()` now reaches only the account the API key (or
  connected app) acts on, and is removed when that credential is revoked; a
  key added from the dashboard still reaches every account where you are an
  owner or member. No API change.

- **`ssh_keys.remove()` documents that it removes only a key bound to this
  account**, sync and async. With an API key or connected app, the platform now
  removes only a key whose `reach` is `this_account`. A key added from the
  dashboard, or with an API key before keys were bound to an account (`reach`
  `everywhere`), raises `NotFoundError` like a key bound to another account, so
  a leaked credential cannot take away SSH access you use on your other
  accounts; remove such a key from the dashboard. `mandala-py ssh-key rm`
  behaves the same way. Documentation only; no SDK change.

- **The `builds` and `templates` documentation says which methods need an
  account-wide key**, sync and async. The platform refuses an API key confined
  to a workspace with a 403 (`PermissionDeniedError`) on every build route and
  on publishing, reading the account's own template back and retiring one;
  such a key can still list templates, read `system` ones and launch a
  computer from a template by its ref. `builds.start()` no longer says build
  secrets resolve in the key's scope: they resolve among the account-wide
  secrets. `builds.list()` no longer describes what a workspace-scoped key
  sees in a build listing. Documentation only; no API change.

- **A bound `computers.launch()` returns within moments of its secrets
  landing**, rather than up to a whole poll interval later, sync and async.
  `wait_for_secrets`, `wait_for_browser_proxy`, `wait_for_egress_proxy` and
  `wait_for_desktop` (and the matching `launch()` stages) now poll 0.25s after
  their first read, doubling up to `poll`, which stays the ceiling and keeps
  its default. A poll that failed still waits `poll`, or the `Retry-After` the
  platform sent.

- **`Webhook.disabled_reason` documents `"plan"`.** When the account moves to
  a plan without webhooks the platform disables its subscriptions with
  `disabled_reason="plan"`, refuses `enabled=True` with a 402 meanwhile, and
  enables them again, oldest first up to the plan's allowance, when a plan with
  webhooks is chosen. `enabled` and `disabled_reason` used to name only
  `"customer"` and `"failing"`. The field stays a plain string, and
  `is_failing` stays false for `"plan"`. Documentation only; no API change.

- **`clipboard()` says which new computer fixes a missing `xclip`.** A
  computer whose image has no `xclip` is refused with a permanent 400; the
  documentation used to say to install `xclip` in the guest or create a new
  computer, and now says the new computer must be created from an image that
  includes it, matching the platform's corrected refusal. The refusal's
  sentence comes from the platform. Documentation only; no API change.

- **The clipboard docs name the Wayland tool.** `clipboard()` and
  `set_clipboard()` on `Computer` and `AsyncComputer`, `VncConnect` and the
  README said the clipboard needs `xclip` in the guest, which is only the X11
  half: a Wayland image such as Omarchy needs `wl-clipboard`
  (`wl-paste`/`wl-copy`) instead, and the platform's permanent 400 there names
  that tool. They now name the tool each desktop needs, with `desktop` saying
  which. Documentation only; no API change.

## [0.9.0] — 2026-09-30

### Changed

- **`computers.launch()` now waits for the desktop session** on a Linux
  computer, sync and async, after its guest, secrets and proxy waits and
  inside the same readiness budget. The guest agent answers a few seconds
  before the desktop user is logged in, and an `exec(..., desktop=True)` sent
  in between was refused with a `ConflictError` "no active desktop session". A
  computer that never gets a desktop session now makes `launch()` raise a
  `TimeoutError` instead of returning.
- **`reason` words `name_taken` and `stale_revision` are permanent.** The
  secret store's 409s for a name the account already uses and for a stale
  `revision_id` now carry them, and `is_transient()` answers `False` for a 409
  carrying either rather than calling it a conflict worth sending again.
  `Secrets.set()` still reads again and retries as before.
- **413 stays `FileTooLargeError`** (the TypeScript SDK calls it
  `TooLargeError`); 502 stays a bare `APIError`, and 521-523 stay
  `OriginUnreachableError` with the SDK's own wording, as in the TypeScript
  SDK. Now pinned by tests.
- **`mandala-py logout` with no saved profile exits 0** and says `Not logged
  in; nothing to remove.` (with `--json`, `removed: false`). A named profile
  that is not saved while others are is still `not_logged_in`.
- **`mandala-py workspaces get` and `workspaces members` take a workspace
  name** as well as an id, resolved as `rename` and `rm` resolve one: an id is
  sent as it is, a name that fits one workspace becomes its id, and a name
  that fits more than one is refused (`ambiguous_workspace`) with their ids.

### Added

- **`mandala-py move COMPUTER --ram-mb N [--cpu N] [--disk-gb N] [--wait]` and
  `mandala-py moves list [--computer C]`**: move a stopped computer to another
  host in its region that can run a size its own host cannot (the step a
  resize refused with `move_required` offers), and list the moves running or
  finished in the last day. With `--wait`, `move` exits 0 only when the move's
  state is `done`; `moved`, `failed` and `lost` exit 1 with a note. `move` is a
  top-level verb, as `terminal` and `scp` are: this CLI has no `computers`
  group.
- **`mandala-py secrets get NAME|ID [--workspace ID]`**: one secret's metadata
  (id, name, scope, revision and dates, never its value), found by name or id
  as `secrets rm` finds one, in the saved default workspace when `--workspace`
  is not given.
- **`mandala-py workspaces use` and `workspaces current`**: save a default
  workspace, by name or id, for a saved profile; `secrets list`, `set` and
  `rm` and `api-keys create` then use it when `--workspace` is not given (an
  explicit `--workspace` wins; `workspaces use --clear` goes back to
  account-wide). `current` says which workspace applies and why: the key's own,
  the profile's default, or none. The default is kept in a new
  `~/.mandala/defaults.json`, keyed by profile and account and shared with the
  npm `mandala` CLI, so `credentials.json` and older readers of it are
  unaffected. `use` is refused with `MANDALA_API_KEY` set, and for another
  workspace when the profile's key is confined to one; `logout` removes the
  profile's default. A `defaults.json` that cannot be read is ignored with a
  note by `secrets list`, but `secrets set`, `secrets rm` and `api-keys create`
  refuse without sending anything rather than act account-wide (pass
  `--workspace`, or fix or delete the file).
- **Workspace create, rename and delete**: `client.workspaces.create(name)`,
  `rename(workspace_id, name)` and `delete(workspace_id)` (sync and async), and
  `mandala-py workspaces create`, `rename` and `rm --yes` (by name or id). They
  need an owner's account-wide key; a key confined to a workspace is refused
  with `PermissionDeniedError`. Deleting a workspace revokes every API key
  confined to it and returns a `WorkspaceDeleted` whose `revoked_keys` says how
  many; its computers are kept. `mandala-py workspaces rm` without `--yes` is
  refused before any request (`confirmation_required`). A `rename` or `rm`
  target shaped like a workspace id (`wsp-` and twelve hex) is always sent as
  that id, never matched against workspace names, so a retried `rm` of an
  already-deleted workspace answers not found instead of deleting one named
  like it. Needs a platform that has these routes; an older one answers 405.
- **A click repeat count**: `click`, `right_click` and `middle_click` (sync
  and async) take `count=`, 1 to 10, pressing the button that many times at
  double-click pacing. Needs a platform that accepts `count`; an older one
  answers 400.
- **Post-action window context on every input action** (sync and async): the
  clicks, `move`, `drag`, `mouse_down`, `mouse_up`, `scroll`, `paste`, `key`,
  `hold_key` and `wait` take `context=True` and then return an `InputContext`
  — the windows `windows()` lists by default and the `focused` one, as they
  stand just after the action — instead of `None`. `type(..., context=True)`
  returns a `TypeResult` with the `mechanism` and the `context`; without
  `context` it returns the mechanism as before. When the windows cannot be
  read, `windows` is `None` and `error` says why; the action still happened.
  New exports: `InputContext`, `TypeResult`.
- **A `User-Agent` naming this SDK and its version**:
  `mandala-computer-py/<version> python/<version> httpx/<version>`, in place of
  httpx's default, so the platform can tell which client and release sent a
  request. The new `user_agent=` option on `Client` and `AsyncClient` appends
  your own token, such as `my-app/1.2`.

- **`mandala-py operations list|get|wait`**, as `mandala operations` has them:
  `list` newest first with `--computer` (a name or an id), `--idempotency-key`,
  `--limit` and `--cursor`; `get ID`; and `wait ID` with `--timeout-ms` and
  `--poll-ms`, exiting 1 with `operation_failed` when the operation fails.
  Each takes `--json`.

- **`Computer.wait_for_desktop()`** (and the `AsyncComputer` twin) polls a
  no-output `true` in the desktop session until it finishes with exit 0; a
  probe that times out inside the guest is polled through, not taken as a
  session. It returns at once for a Windows guest or a computer whose `os` is not reported. An absent
  `desktop` field is an X11 desktop and is waited on.

- **`Computer.delete(delete_snapshots=...)`** (and the async twin), the name
  the other clients use for `purge_snapshots=`, which still works and is
  deprecated in the docstring only. Both with different values raise
  `TypeError`.
- **`usage.read(from_=..., to=...)`**, the wire's names for `since=`/`until=`.
  Naming one bound both ways raises `TypeError`.

### Fixed

- **`computers.launch()` resent under its key no longer trusts a replayed
  create answer.** A create answered with `Idempotent-Replayed: true` is the
  first call's, up to 24 hours old, so launch now reads the computer afresh
  before acting on it: a start that attempt reported failed is sent again
  instead of raising "did not start" at once, and a computer stopped or
  suspended since is started instead of waited on until the budget ran out.
- **A failed `launch()` carries the create's `idempotency_key`**, not the key
  of the later stage that failed (such as the start's). Resending `launch()`
  with `idempotency_key=err.idempotency_key` returns the same computer; the
  start's key, sent on a create, would have built a second one.
- **`ephemeral()` whose block deleted the computer itself** no longer raises
  `NotFoundError` on the way out, and no longer warns that the computer is
  "still running and still billable" when the block raised. A 404 from the
  cleanup delete is success.
- **A failed read after `start()`, `stop()`, `suspend()` or `restart()`** now
  raises a `MandalaError` saying the action succeeded and must not be sent
  again, with the read's error as its cause, instead of a `ConnectionError`
  that `is_transient()` called worth retrying (a retried restart resets the
  computer twice).
- **Error messages from RFC 9457 bodies**: a `{title, detail}` body, which an
  edge in front of the platform answers with, now gives `detail` (or `title`)
  as the message instead of `HTTP <status>`. Statuses this SDK words itself
  keep that wording.
- **A base URL with a query or a fragment is refused**, given to the
  constructor or in `MANDALA_BASE_URL`, with the same `CredentialError` a
  credential file's base URL gets. Every path is joined onto it as a string,
  so a query swallowed the path after it.
- **`scroll()` `amount` is capped at 50 and `wait()`/`hold_key()` at 30
  seconds**, the platform's own limits, and refused locally with `ValueError`
  before a request is made.
- **A `write_file()` body over 64 MiB raises `FileTooLargeError`**, the class
  the platform's 413 arrives as, instead of a bare `ValueError`. It is also a
  `ValueError`, so existing handlers still catch it.

### Documentation

- The `api-keys` CLI help, the README and the `ApiKeys` and
  `PermissionDeniedError` docstrings name the real dashboard control that
  allows a key to manage keys: Settings → Credentials → API keys → the key's
  menu → **Allow managing keys**. They used to point at a "Manage keys"
  checkbox that does not exist.
- The `secrets` argument's docstring on `computers.create()` (sync and async)
  now points to Settings → Credentials → Secrets, where the account's secrets
  are kept, instead of a Secrets tab under Settings that no longer exists.

## [0.8.0] — 2026-09-29

### Added

- **`computers.launch()` takes `idempotency_key=`**, sync and async, sent on
  its create only. After a dropped connection or a timeout on that create,
  launching again with the same arguments and the error's `idempotency_key`
  answers the first create's computer, and launch carries on waiting for it.
  A start launch sends itself and the waits after it are other calls: their
  failures carry the start's key or none, so recover from them through the
  computer's id, which the error's message names. This makes the 0.7.0
  entry's "`computers.create` (and so `launch`)" true of the keyword too.
- **`ModelProviderError`**, an `APIError` raised by `agent()` and
  `agent_once()` (sync and async) for a 402. On the agent routes a 402 is the
  model API's `billing_error` for the account behind `model_key`, relayed as
  it came, not the Mandala plan; see Changed. It is also raised for a 404 or
  413 the model API answered; see Fixed.
- **`screenshot_info()`**, sync and async: `screenshot()`'s request, answered
  as `ScreenshotInfo(data, content_type, suspended)`. `suspended` is the
  platform's `X-GC-Frame: suspended` marker for a suspended computer's saved
  frame, which the bytes cannot show when `width` is set.
- **`AgentResult.steps_taken`**: the steps an `agent_once()` run took, from the
  `steps_taken` its body carries. Empty on a streamed result.
- **`RateLimitError.limit`, `.remaining` and `.reset`**, from the
  `RateLimit-Limit`, `RateLimit-Remaining` and `RateLimit-Reset` headers; each
  `None` when absent, or when the value is not a plain whole number of at most
  18 digits. The README shows how to read the same headers on a successful
  answer with an `httpx` event hook, and says that such a hook turns off the
  SDK's opt-in retries of connection failures seen before a response.

### Changed

- **`mandala-py` spells an escaped character as the TypeScript CLI does**:
  `\uXXXX` with four lowercase hex digits, so a newline in a printed name or
  error message now reads `\u000a` rather than `\x0a`, and ESC `\u001b`
  rather than `\x1b`. It also escapes the three bidi marks it missed, U+061C
  (Arabic letter mark), U+200E and U+200F (left-to-right and right-to-left
  marks), so it now escapes everything the TypeScript CLI does. One
  difference remains: `mandala-py` also escapes the Unicode line and
  paragraph separators, as `\u2028` and `\u2029`, which the TypeScript CLI
  prints as they are. `--json` output is unchanged.
- **A 402 from `agent()` or `agent_once()` raises `ModelProviderError`, not
  `PlanLimitError`.** Nothing inside an agent run consults the plan: the
  platform's mid-run recheck covers the credential, the role and the account's
  standing and answers only 401 or 403 with reason `revoked`, and a 402, 504
  or 529 there is the model API's own status for the account behind
  `model_key`. The docs no longer say a plan downgraded mid-run stops a run.
  `is_transient()` still answers `False`.
- **A model API 504 on `agent_once()` raises a plain `APIError`, not
  `GatewayTimeoutError`.** The platform relays the model's `timeout_error`
  with the run's usage and steps in the body (on `e.agent`), so the connection
  was not cut; `agent()` already reported the same 504 this way. A body-less
  504 or 524 is still `GatewayTimeoutError`.
- **`open()` picks a browser the image has, and raises when none starts**
  (OPL-3705). It used to run `nohup firefox <url> &`, which exits 0 whether
  or not a `firefox` exists, so on the Omarchy image — Chromium and no Firefox
  — it opened nothing and reported success. It now uses the first of
  `firefox-esr`, `firefox` and `chromium` that `command -v` finds, looked up
  before the launch is detached, and raises `MandalaError` on a non-zero exit
  (127 with `no browser (firefox-esr, firefox or chromium) on this image` when
  there is none) or a timed-out wait.
- **Template `publish()` 409s are permanent.** The four publish refusals — a
  different document under a published ref, a retired ref, and the two
  per-account ceilings — clear by nothing but a changed request, and came with
  no `reason`, so `is_transient()` called them worth retrying. `publish()`
  now raises them as a `ConflictError` whose `reason` is the platform's own
  permanent word, or `"exists"` where it sent none or sent a word this version
  does not recognise. A clearing word (`contention` or `starting`) is kept as
  the platform sent it, and `is_transient()` answers `True` for it.
- **`wait_until_running()`, `wait_for_guest()`, `wait_for_secrets()`,
  `wait_for_browser_proxy()`, `wait_for_egress_proxy()` and `launch()` raise at
  once on a `half-removed` computer** — one whose deletion stopped partway and
  took its disk — instead of polling to their timeout or telling the caller to
  call `start()`. Deleting it again is what clears it.

### Fixed

- **A 404 or 413 the model API answered on `agent()` or `agent_once()` is
  raised as `ModelProviderError`** (sync and async), not `NotFoundError` or
  `FileTooLargeError`. The platform relays the model API's own failures with
  the message prefixed `model API: `; a 404 there is usually a model name the
  provider does not know, and a 413 a request it found too large, not a
  missing computer or a transfer to page. The platform's own 404 and 413 on
  these routes carry no prefix and keep their classes. `agent_stream()` still
  yields the failure as an `AgentFailed` event.
- **`is_transient()` answers `False` for a 429 the model API answered an
  agent run with after the run had already taken steps** (`agent()` and
  `agent_once()`, sync and async). The wait is the model provider's, but the
  steps are on the desktop, and sending the same prompt again repeats them;
  read `e.agent` before running again. Steps count as taken when the error
  body lists them, or, on `agent()`, when the stream delivered a step before
  the failure. The same relayed 429 before any step, and the platform's own
  429 on the agent routes, are still `True`.
- **A 429 the model API answered on `agent_once()` has `limit`, `remaining`
  and `reset` set to `None`** (sync and async), as a streamed one already
  did. They came from the platform's `RateLimit-*` headers, the caller's
  Mandala budget, which did not refuse the call. `retry_after` stays: it is
  the model API's own wait, forwarded. The platform's own 429 on the agent
  routes keeps all three.
- **`mandala-py` escapes control and bidirectional characters in every name,
  id, timestamp and error text it prints, not only in `whoami`.** Every
  listing (secrets, webhooks and their deliveries, SSH keys, API keys,
  workspaces, members) escapes each cell; the lines `secrets set`/`rm`,
  `ssh-key add`, `ssh-access`, `ssh --setup`, `browser-proxy` and
  `egress-proxy` print escape the values they quote; and so does every
  refusal that names a computer, a secret or the platform's reason, such as
  the list of computers after an unknown name. A computer, secret or key
  named with a right-to-left override (U+202E), an escape sequence or a
  newline now prints as `\u202e`, `\u001b` or `\u000a` rather than
  reversing, driving or forging part of the terminal's output. `--json`
  output is unchanged.

- **`mandala-py ssh`, `ssh --setup` and `ssh-config` refuse a computer id
  OpenSSH could misread**, rather than handing it to `ssh` or writing it into
  `~/.ssh/config`. The id is ssh's destination and `HostKeyAlias` and the
  block's `HostName`, so one holding a newline could have added a directive
  such as `ProxyCommand`, and one starting with `-` would have been read as
  an option. The refusal names the id escaped, under the `--json` error code
  `invalid_response`, before anything is registered, printed, written or run.
  Every id the platform issues is accepted as before.

- **`mandala-py ssh-config` no longer writes a computer's name as its `Host`
  when ssh would also read that name as another destination**: a dotted
  name shaped like a hostname (one ending in a dot, as `github.com.` does, or
  in an all-letter or `xn--` label, as `github.com` and `corp.internal` do),
  an IPv4 address in any form the resolver reads (`10.5` is `10.0.0.5`), a
  bare decimal or `0x` number, `localhost`, the gateway's alias
  `mandala-gateway`, or another computer's id, compared without regard to
  case as OpenSSH does. A block under such a name took over every connection
  made there, so a computer a teammate named `github.com` received the
  pushes meant for GitHub. The block uses the computer's id instead, and a
  note on stderr says so, with the name escaped; for such a name the
  `--json` output's `host` and `config` carry the id rather than the name,
  and `--write` replaces a block written earlier under the name with one
  under the id, so `ssh <name>` stops reaching that computer and
  `ssh <id>` does. Other names, dotted ones such as `ubuntu-24.04` or
  `py3.12` included, are used as before.
  Upgrading changes nothing in `~/.ssh/config` by itself: `--write`
  replaces only the block of the computer it is run for, so a block an
  earlier version wrote under such a name stays until you run
  `mandala-py ssh-config <computer> --write` again for that computer. To
  find one, read the `Host` line after each
  `# >>> mandala computer <id> >>>` marker in `~/.ssh/config`, and run
  `--write` again for any whose `Host` is a hostname, an IP address, a bare
  number, `localhost`, `mandala-gateway`, another computer's id, or a name
  another computer also has (for a computer that no longer exists, delete
  its block, markers included).

- **`mandala-py ssh-config` refuses as a `Host` every IPv4 form macOS
  reads**, not only those `inet_aton` takes: a part with a leading zero and
  an `8` or `9` (`08.0.0.1` is `8.0.0.1` there, and `192.168.1.09` an
  address), an empty `0x` part (`0x.1` is `0.0.0.1`), and a part too big for
  its bytes. A block under such a name took over the connections macOS's ssh
  made to that address. The check no longer asks the local `inet_aton`, so
  the same names are refused on every platform. The block uses the
  computer's id instead, with the same stderr note as for the other refused
  names.

- **`mandala-py ssh-config` uses the computer's id as its `Host` when a
  block already in `~/.ssh/config` uses the name for another computer**, as
  its `Host` or as its id, compared without regard to case: one written with
  another account's API key, say, which the listing the name was checked
  against does not show. `ssh <name>` went to whichever of the two blocks
  came first. A note on stderr says so, with the name escaped, and `--json`'s
  `host` and `config` carry the id. The computer's own earlier block never
  counts, and `--write` still replaces it where it stands. The file is only
  read, in print mode too; one that is missing or cannot be read holds no
  blocks. When the id itself is already another computer's `Host` there (one
  named after this computer's id, say), there is no other name to use, so
  `ssh-config` refuses, in every mode, with a `conflict` error naming that
  computer: it prints and writes nothing, since a second block under the id
  would never be reached and `ssh <id>` would go to the other computer.
  Remove that block, then run again.

- **`mandala-py whoami` escapes every field it prints**, not only the names
  and email: the user, account, workspace and key ids, the account's status
  and the role are the platform's text too, and a control character in one
  of them reached the terminal raw. Each line is now escaped whole.

- **`mandala-py` names a failed call's ids in text mode too**, as `--json`
  already did: after the error line, a second stderr line gives the operation
  id, idempotency key and request id the failure carries (each only when
  present), escaped as printed names are. The error line itself is escaped
  the same way, since its text can come from the response: a newline or
  escape sequence in it can no longer forge a line or drive the terminal.

- **`Computer.schedule()` / `AsyncComputer.schedule()` no longer overwrite
  `snapshot_schedule`** with their answer, which reported a computer with no
  schedule as a disabled 00:00 UTC window. The property is the computer
  record's field: `refresh()`, `set_schedule()` and `clear_schedule()` update
  it.

- **`drag()` and `scroll()` refuse `modifiers` given as a single string**,
  sync and async, with a `ValueError` before any request, instead of holding
  each of its letters: `modifiers="shift"` was sent as `s+h+i+f+t`. Pass a
  tuple such as `("shift",)`. The click methods take their modifiers as
  separate arguments and are unchanged.

- **`mandala-py ssh-config` reads a `~/.ssh/config` that holds a byte that
  is not UTF-8**, such as a Latin-1 comment. Such a file read as holding no
  blocks at all, so a name or id another computer's block already used went
  unnoticed in print and `--json` modes. The file is read in the system's
  text encoding, as `--write` reads it, so a block `--write` moves keeps its
  bytes; only when that fails is the byte read as a replacement character,
  and the blocks around it are found. `--write` still fails on such a file,
  as before.

- **`mandala-py ssh-config` counts every alias of a hand-edited block's
  `Host` lines**, read the way OpenSSH reads them: `Host dev # mine`,
  `Host other dev`, `  host=dev`, `Host "dev"`, `Host 'dev'` and a second
  `Host` line all put `dev` in that block. Only spaces and tabs separate
  aliases, as for ssh: a no-break space does not, so the `#` after one starts
  no comment. Only the whole first `Host` line counted before, so a name
  such a block used could still be written under, and `ssh <name>` went to
  whichever block came first. Negated patterns (`!dev`) do not count, and a
  wildcard pattern is compared as written, not expanded.

- **`mandala-py ssh-config` no longer refuses forever when two computers
  are named after each other's ids** (say `vm-1` named `vm-other` and
  `vm-other` named `vm-1`, in two accounts). The one written second fell
  back to its id, which the first one's block held, and removing that block
  only moved the refusal to the other computer. `--write` now puts both
  under their ids in one write: it changes only the other block's `Host`
  line, to its id, and a note on stderr says so. Without `--write` it still
  refuses, and the `conflict` error says that `--write` moves both. A block
  with more than the one alias the CLI writes, or whose id another block
  uses as a `Host`, is refused as before, and so is a config holding a byte
  that is not valid in the system's text encoding, which `--write` cannot
  rewrite: that error says to fix the byte first.
- **`mandala-py ssh-config --write` removes a second copy of the computer's
  block or the gateway's block**, one an earlier `mandala` CLI appended to a
  `~/.ssh/config` saved with CRLF line endings, instead of leaving it routing
  its old `Host` alias. A copy followed by a line of your own before the next
  `Host` or `Match` line is left in place, since that line belongs to the
  copy's `Host` and removing the copy would apply it to other hosts. A later
  copy whose `# <<< mandala … <<<` line was deleted is left in place, with
  every copy after it.

### Documentation

- **Idempotency after a `5xx` (corrects the 0.7.0 entry).** 0.7.0 said a key
  never answers the result after any `5xx`. That holds only for a `5xx` that
  names an `operation_id`: the key is spent, and resends answer `409
  idempotency_outcome_unknown`. A `5xx` naming none may have been refused
  before the call was sent anywhere, which releases the key, and a resend is
  carried out. Resending under the same key is safe after any `5xx`. Keys are
  kept per credential scope, so `operations.list(idempotency_key=...)` finds
  only operations a credential of the same scope reserved.
- A replayed create, clone or rename answer has `vnc` `None`: the platform
  strips desktop credentials from stored answers; `refresh()` fetches them.
- `agent_once()` on the hosted API is cut at about two minutes with a
  body-less 524; the run is stopped and its usage and steps are lost, so the
  "work usually carries on" advice for `GatewayTimeoutError` does not apply.
- `snapshot()` documents the admission 503: manual captures on one account are
  admitted one at a time, and after a 503 look for a `capturing` row before
  retrying.
- `builds.start()` and the README document `spec.secrets` (by id and `as`,
  resolved in the key's scope and frozen at submit, at most 32) and which of
  its refusals are worth retrying; `spec.from` must be a `system/...`
  template; a document with `spec.env` counts as one to build.
- `build_digest_needs` quotes the platform's current sentence; the SDK no
  longer claims it says how or where to compute the digest.
- `set_idle_suspend(0)` is documented: never suspend, capped per plan, with
  `PlanLimitError` past the cap; the maximum is 10080 minutes.
- `Computer.status` documents `half-removed` and the closed set of six.
- `Snapshot.state` no longer claims a listing puts `capturing` rows first;
  `ApiKeys.create` and `mandala-py api-keys create --name` state which
  characters a key name may not contain.

## [0.7.0] — 2026-09-27

### Added

- **An egress proxy for all of a computer's outbound TCP:** `egress_proxy=`
  on `computers.create` and `launch` (an `EgressProxyArgs`: `server`, and
  optionally `credentials_secret_id`), `Computer.set_egress_proxy(proxy |
  None)` to replace or remove it, and the `egress_proxy` / `egress_proxy_pending`
  properties, sync and async. The server is `http://`, `https://` or
  `socks5://` with an explicit port; `credentials_secret_id` names a secret
  holding `user:password` that the computer's host signs in with and the
  computer never receives. It fails closed, drops UDP to the internet and
  ICMP, and does not proxy DNS. A key an egress proxy does not have (such as
  `bypass`) is a `ValueError` before a request is sent. The `mandala-py` CLI
  gains `egress-proxy get|set|clear`, whose `set` keeps the current
  credentials for an unchanged server as `browser-proxy set` does. New
  exports: `EgressProxy`, `EgressProxyArgs`.

- **`Idempotency-Key` on every lifecycle call:** `computers.create` (and so
  `launch`), `clone`, `start`, `stop`, `suspend`, `restart`, `rename`,
  `resize`, `set_idle_suspend`, `set_browser_proxy`, `relocate`, `delete`,
  `snapshots.restore` and `snapshots.clone` send one, sync and async — a fresh
  random key per call, or your own through the new `idempotency_key=` keyword
  (1 to 255 printable ASCII characters, no spaces; anything else is a
  `ValueError` before a request is sent). An exception that leaves the outcome
  unknown — a dropped connection or timeout after the request went out, a
  `5xx`, or the platform's `409` `idempotency_in_progress` /
  `idempotency_outcome_unknown` — carries the key as `idempotency_key`. After
  a dropped connection, a timeout or `idempotency_in_progress`, calling the
  same method again with it answers the first call's result instead of doing
  it twice. After a `5xx` it never does: every resend under that key raises
  `ConflictError` with code `idempotency_outcome_unknown`, so read the
  computer, or the operation the error names, instead of resending — and do
  not resend under a new key, which may do the call a second time.
  `operations.list` takes `idempotency_key=`,
  `Operation.idempotency_key` says which key started one (`None` when none, or
  on an older platform), `delete` is a documented kind, and `is_transient` is
  `False` for `idempotency_outcome_unknown`.

- **Lifecycle operations:** `client.operations.get(operation_id)`,
  `list(computer_id=, limit=, cursor=)` and `wait(operation_or_id, timeout=,
  poll=)`, sync and async, over the platform's `GET operations` and
  `GET operations/{id}`. `wait` returns on `succeeded` and raises the new
  `OperationFailedError` (with the platform's `code` and `detail`) on
  `failed`. `succeeded` means the platform finished its step, not that the
  desktop has booted: keep `wait_for_guest()` for that. `kind` and `state` are
  open strings, since the platform adds kinds. The id is surfaced as
  `computer.operation_id` (after a create, a clone, and each start, stop,
  suspend, restart, rename or resize through the handle; a refresh keeps it),
  `move.operation_id` on what `relocate` accepted, and on
  `snapshots.restore()`, which now returns a `LifecycleAck` rather than
  `None`. New exports: `Operation`, `OperationError`, `OperationPage`,
  `LifecycleAck` and `OperationFailedError`.
- **A proxy for a computer's browsers:** `browser_proxy={"server": ..., "bypass":
  [...]}` on `computers.create()` and `launch()`, and
  `computer.set_browser_proxy(proxy)` where `None` removes it (sync and
  async); `computer.browser_proxy` (a `BrowserProxy`) and
  `computer.browser_proxy_pending` read it back, and
  `computer.wait_for_browser_proxy()` waits until the guest has it (its
  `expect_browser_proxy` option waits past a read that leaves the setting out,
  and a computer with none whose start is admitted is waited on until it runs,
  so a proxy removed while it was stopped is gone first). `launch()` waits for
  it when the create carried one. Which proxies are accepted is the platform's
  rule, so a refused value is its 400, not a check here. The CLI takes
  `mandala-py browser-proxy get | set COMPUTER URL [--bypass LIST] [--wait] |
  clear COMPUTER [--wait]`; `--wait` on a stopped computer with no start under
  way says the change is stored rather than failing, and an empty bypass entry
  is refused. New exports: `BrowserProxy` and `BrowserProxyArgs`.
- **Screenshot shaping: `region`, `scale`, `format` and `quality`** on
  `computer.screenshot()` (sync and async), over the platform's new query
  parameters — a crop `(x, y, width, height)` in screen pixels, a shrink factor
  in (0, 1], `"png"` or `"jpeg"`, and a JPEG quality of 1-100 — for a cheaper
  frame to hand a model. A scale beside a width, a quality on a PNG and
  malformed values raise `ValueError` before anything is sent. A suspended
  computer refuses a crop, a scale, a PNG or a quality with `ConflictError`
  whose `reason` is `"unavailable"`.
- **`client.api_keys.list()`, `create(name=, workspace_id=)` and
  `revoke(key_id)`**, and **`client.account.whoami()`** (sync and async), over
  the platform's new `GET whoami` and `GET|POST api-keys`,
  `DELETE api-keys/{id}`. The key routes need the calling key's opt-in "Manage
  keys" permission, granted only from a dashboard session; without it they
  raise `PermissionDeniedError` carrying the platform's sentence. A minted key
  is answered once, as `ApiKeyCreated.key`, and never has the permission
  itself.
- **`mandala-py whoami`, `api-keys list | create | revoke`, `logout` and
  `--version`.** `logout` forgets one profile saved by `mandala login`, under
  the same lock file, and prints the id of the key it held, which stays valid
  until revoked; `api-keys create` prints only the new key on stdout. For a
  workspace-scoped key, `whoami` names what the platform withholds from it
  (the user's name and email, the account's name and plan) instead of
  printing them empty: `User usr-1 (name and email withheld from a
  workspace-scoped key)` rather than `<> (usr-1)`, and `Account: acc-1,
  active (name and plan withheld …)` rather than `(unnamed)` and `plan ,`.
- **`computer.wait_for_secrets()`** and **`computer.secrets_delivering`** (sync
  and async). A computer comes back `running`, and its guest answers, a few
  seconds before its secrets land. The wait polls until the platform's
  `secrets_delivering` is false (or, on a platform that predates it, until the
  receipt names the latest delivering start), and raises instead of waiting out
  its timeout for a delivery that failed, a stopped computer the platform says
  has no start admitted, or a create's computer whose first start failed
  (`start_error`, kept past the refresh that clears it); a host that does not
  say is waited on. `expect_secrets=True` tells it secrets are bound, so a read
  that leaves the bindings out is waited past rather than taken for "nothing
  bound" — unless that read says outright that nothing is starting, which is
  refused as above. A restart delivers bound secrets again and reads `running`
  before they land. Called after `restart()`, it waits for them on a platform
  that reports that redelivery as `secrets_delivering`; on one that does not,
  `secrets_delivering` may read false before the values land, and on a
  platform that predates the field the wait falls back to the receipt as
  above. Either way the wait can return before the values land.
- **`mandala-py --json` failures carry an error code.** A failure under `--json`
  writes `{"error": {"code", "message", "status"?, "reason"?}}` as one line on
  stderr, with nothing on stdout. `code` is one snake_case word, the same
  vocabulary as the npm `mandala` CLI (`not_found`, `unauthenticated`,
  `conflict`, `invalid_arguments`, …). A usage error is one too, `ssh --setup`
  included, and `--json` counts however argparse lets it be abbreviated.
- **A browser proxy's credentials:** `credentials_secret_id` on `BrowserProxy`
  and `BrowserProxyArgs`, the id of a secret whose value is `user:password`
  for an upstream that asks for one. It is read back and sent on, so
  `set_browser_proxy(computer.browser_proxy)`, or a `dataclasses.replace()` of
  it, keeps the credentials; before this the read dropped the id and a
  mapping carrying it was refused, so that read-modify-write removed them and
  every browser on the computer was then answered 407 by its upstream. The
  secret must be bound to the computer as a file, and a change that leaves the
  id out removes the credentials, since the setting is replaced whole. A value
  that is not a secret's id raises `ValueError` before any request.
  `mandala-py browser-proxy set` keeps the proxy's current credentials when
  the server is unchanged, unless given `--credentials SECRET_ID` or
  `--no-credentials`; a set that names a different server with neither is
  refused before any change, since the credentials are sent to the proxy on
  every request and belong to the server they were set for. `get` and `set`
  print which secret it uses.

- **Workspaces:** `client.workspaces.list()`, `get(workspace_id)` and
  `members(workspace_id)`, sync and async, over the platform's
  `GET workspaces`, `GET workspaces/{id}` and `GET workspaces/{id}/members`.
  `get` of an id the key cannot see raises `NotFoundError`; `members` raises
  `PermissionDeniedError` for a key confined to a workspace. New exports:
  `Workspace`, `WorkspaceMember`.
- **`mandala-py workspaces list | get ID | members ID`:** the same three
  reads from a shell, as tables (`--json` for the platform's rows), with
  names and emails escaped as `api-keys list` escapes them. `list` gives the
  id that `secrets --workspace` and `api-keys create --workspace` take;
  `members` needs an account-wide key (`--json`: `code` `permission_denied`,
  `status` 403), and `get` of a workspace the key cannot see is `not_found`.
- **`NO_BROWSER_PROXY`:** `browser_proxy=NO_BROWSER_PROXY` on
  `computers.create()` and `launch()` (sync and async) sends
  `"browser_proxy": null`, creating the computer with no browser proxy even
  when its template carries a default (`spec.browser_proxy`). Leaving
  `browser_proxy` at `None` still omits the key, so the template's default is
  inherited. New exports: `NO_BROWSER_PROXY` and its type, `NoBrowserProxy`.
- **`computer.wait_for_egress_proxy()`** (sync and async) waits until the
  computer's host holds its egress proxy's credentials
  (`egress_proxy_pending` false on a running computer), and `launch()` calls
  it when the create's `egress_proxy`, or the computer's, names
  `credentials_secret_id`: until then every connection the computer opens is
  closed.
- **`modifiers=` on `drag()`** (sync and async), keys held for the whole
  drag, sent as `click()` and `scroll()` send theirs.
- **`ApiKey.minted_by_key_id`** (and so on `ApiKeyCreated` and
  `Whoami.key`): the id of the key that minted this one over the API, kept
  after that key is revoked; `None` for a dashboard key. Revoking a key does
  not revoke the keys it minted, so this is how to find them.
  `mandala-py api-keys list` prints it as `MINTED BY`. Keyword-only, at the
  end of the constructor.
- **`APIError.code` and `APIError.operation_id`**, read-only, from the error
  body's `code` (such as `idempotency_in_progress` or
  `idempotency_outcome_unknown`) and `operation_id`; `None` when absent.
  `OperationFailedError.code` is unchanged.
- **`ComputerDeletion.operation_id`**: the delete's lifecycle operation, from
  `delete(detailed=True)`. Keyword-only, at the end of the constructor.
- **`mandala-py --json` failures carry the call's ids:** `request_id`,
  `idempotency_key` and `operation_id` in the `error` object when the failure
  has them.

### Changed

- **`set_schedule()` keeps the window it is not told about** (sync and
  async). `hour`, `minute` and `tz` now default to `None`, meaning "keep the
  current schedule's value": it reads the computer record first and sends
  its `snapshot_schedule` back, falling back to 04:00 UTC only for a computer
  with none. The read does not refresh the handle, so a create's
  `start_error` survives it and `wait_until_running()` still fails fast. (It reads the record, not `schedule()`, because that route
  answers a computer with no schedule as a disabled 00:00 UTC one.) The
  platform stores the window whole, so `set_schedule(enabled=False)` used to
  move a 23:30 America/Chicago window to 04:00 UTC while switching it off.
  Passing all three sends no read, as before.
- **`WhoamiUser.email` and `WhoamiAccount.plan` are `str | None`.** The
  platform sends `null` in both for a key confined to a workspace, and they
  were decoded as `""`. A value that is neither a string nor `null` now
  raises `MandalaError`.
- **`computers.launch()` waits for bound secrets** (sync and async). With
  secrets bound it now returns only once they have reached the desktop, inside
  the same readiness budget, so the first command on the returned computer sees
  them. A delivery that failed raises, naming why. A launch with nothing bound
  makes no extra request.
- **`computer.write_file()` returns the byte count** the platform reports, or
  `None` if it did not say (sync and async), as the TypeScript SDK's
  `writeFile` does. It returned `None` always.
- **A mistyped `mandala-py` command prints that command's whole help** under the
  message. An extra argument was reported against the top-level parser, whose
  one-line usage said nothing about the command typed. Extra arguments are now
  counted, never quoted, and an unknown option is named only when it is shaped
  like one: either could be a secret typed where `secrets set` reads stdin.
  A word after `--` is an operand however it is spelled, counted and never
  named as an option, and an option typed before the command that declares it
  (`mandala-py --json secrets list`) is said to belong after it, with its value
  too, however that is typed (`--workspace ws_1`, `--workspace=ws_1`,
  `--workspace='a b'`, `-ss1`, an abbreviation such as `--work`), naming the
  option in full and never the value. With the verb left off or mistyped
  (`--workspace ws_1 secrets lis`), the value is dropped too and the verb is
  what is said to be missing or unknown. A value typed as a separate word is
  still read as the command name, and named as an unknown one, when no
  command follows it at all (`mandala-py --workspace ws_1`) or when the
  command after it is mistyped (`mandala-py --workspace ws_1 secretz list`),
  since there a value and a mistyped command cannot be told apart; typed
  joined (`--workspace=ws_1 secretz list`), it is dropped and the mistyped
  command is what is named. Under `secrets`, no usage error repeats what was
  typed: not an option-shaped word such as `--sk-live-0123`, and not
  argparse's own messages that quote a value (`--keep-newline=VALUE`, an
  ambiguous abbreviation, an unknown verb, which now lists the verbs instead).

### Fixed

- **Documentation corrected against the platform:** `BrowserProxyArgs` and
  `EgressProxyArgs` named a `BadRequestError` that does not exist (a refused
  value is an `APIError` with `status == 400`); revoking a manage-keys key
  does NOT revoke the plain keys it minted; a memory clone gets its own
  network identity before its network comes up and runs beside its source;
  an `egress_proxy` create is never answered from the warm pool, not "always a
  cold boot"; `Computer.clone()` needs the source stopped or suspended; a
  suspended computer's `screenshot()` is its saved JPEG, at most 640 pixels
  wide; `publish()`'s 400 carries every problem in `body["problems"]`;
  `templates.schema()`'s URL needs a key, so save it to a file for an editor;
  `doc_digest` does not change with comments, key order or whitespace;
  `BuildStep.status` can be `unknown`; `PermissionDeniedError` covers a
  missing role, membership or permission; `OriginUnreachableError` leaves the
  outcome unknown; and a 409 reason `running` means stop the computer.
- **`api_keys.revoke()` refuses an API key passed where its id goes** (sync
  and async, and `mandala-py api-keys revoke`). Revoking the key you hold by
  pasting it (`com_...`) put the live key into the request path, where access
  logs record it, and the platform answered 404 and left the key valid. Any
  value starting `com_`, or holding a full key anywhere (behind a byte-order
  mark or zero-width space, in quotes, after `Bearer`), now raises
  `ValueError` ("that is an API key, not a key id; run api-keys list to find
  its id (key-...)") before any request, and neither the error nor the CLI
  repeats the value.
- **A 409 whose `reason` is `running` is permanent.** It is the platform's
  refusal of something only a stopped computer can have, a resize today, and
  nothing clears it by waiting: stop the computer, then send it again.
  `is_transient` called it worth sending again, as it does any other
  `ConflictError`, so a caller looping on it resent the same resize until it
  gave up. It now answers `False`.
- **The CLI escapes control characters in the names it prints.**
  `mandala-py api-keys list`, `api-keys create` and `whoami` printed key,
  workspace, user and account names (and a user's email) as they were stored,
  so a name holding a newline could forge a row and one holding an escape
  sequence could drive the terminal. Each control character (C0, DEL, C1,
  U+2028, U+2029) now prints as a visible escape such as `\x0a`, `\x1b` or
  `\u2028`, and so does each bidi embedding, override and isolate
  (U+202A-U+202E, U+2066-U+2069), which could visually reverse the rest of a
  row. `--json` output is unchanged. The platform now refuses such
  characters in a new key's name; keys named before that keep their names.

## [0.6.0] — 2026-09-25

0.5.1 was never released; everything listed for it is here. Three behaviour
changes to read before upgrading, all under **Changed**: the command is now
`mandala-py` (the package no longer installs `mandala`), a 503 on a change is
no longer transient, and `Computer.type()` now returns the platform's
`mechanism`. A create-only upload's refusals arrive as two new `ConflictError`
subclasses, `FileExistsError` and `CreateOnlyConflictError`; `no_wake`'s
refusal as `ComputerNotRunningError`.

### Added

- **Create-only uploads.** `computer.write_file(path, data, overwrite=False)`
  (sync and async) writes the file only if nothing is at `path`. A path that is
  taken raises the new `FileExistsError` — a `ConflictError` whose `reason` is
  `"exists"`, and Python's built-in `FileExistsError` too, which `is_transient`
  calls permanent — and that request writes nothing. A create-only upload's
  409 with no usable reason (a body that could not be read, or JSON without a
  string `reason`) raises the new `CreateOnlyConflictError`, a `ConflictError`
  that `is_transient` calls permanent and that claims nothing about the path;
  `FileExistsError` is only the platform's explicit `exists`. If an earlier
  attempt's outcome was unknown, the file may be yours: read it and compare
  before choosing another path or overwriting. The default is unchanged: a
  write replaces the file. Linux computers only. `mandala-py scp` gains
  `--no-overwrite` for uploads.
- **The account's secret store.** `client.secrets.list/get/create/replace/delete`
  (sync and async) over `GET/POST /secrets` and `GET/PUT/DELETE /secrets/{id}`,
  each taking `workspace_id` for a workspace's scope. Values are write-only: a
  `Secret` carries its name, id, scope and `revision_id`, never a value. A
  replace and a delete send the `revision_id` a read answered, and a delete
  requires it. `client.secrets.set(name, value)` creates the name or replaces
  its value, matching names ignoring ASCII case as the platform does, and reads
  again up to three times on a conflict. `SecretList` carries the store's
  `limits` and whether `delivery` is available.
- **`mandala-py secrets list | set NAME | rm NAME`**, with `--workspace`. `set`
  reads the value from stdin (one trailing `\n` or `\r\n` dropped; `--keep-newline`
  keeps it) or a prompt that does not echo — never from the command line.
- **A computer's secret state.** `Computer.secret_bindings`,
  `secrets_generation`, `secrets_applied` (a `SecretsReceipt`),
  `secrets_error`, and `secrets_pending`, which is `True`, `False` or `None`
  when the platform could not check — never folded into `False`.
- **`no_wake=True`** on `read_file`, `read_text_file`, `read_file_part`,
  `download_file` and `write_file`: require a running computer rather than
  resume one. The refusal is the new `ComputerNotRunningError`, a
  `ConflictError` that `is_transient` calls permanent.
- **`Computer.list_directory(path)`** lists a guest directory (a bounded
  `GuestDirectory`, with `truncated` and `skipped`).
- **Passive history.** `Computer.signals()` reads the host's passive signals
  from a cursor; `activities()`, `activity()` and `activity_results()` read the
  computer's API activity history. None of them wakes the guest.
- **`Computer.paste(text, shift=False)`**, the input `paste` action.
- **`Computer.delete(..., detailed=True)`** returns a `ComputerDeletion` with
  `ok`, `computer_deleted`, `error` and the per-copy `purge` tally; a queued
  purge answers 202 with `ok` false. The plain form is unchanged.
- `Snapshot.restore_available` and `computer_unreachable`;
  `SnapshotHoldings.computer_present`, `capturing` and `deleting`;
  `Computer.desktop` and `running_ram_mb`; `APIError.method`. A clone's
  `memory_dropped_reason` documents `"capture unrecorded"` and is an open set.

### Changed

- **`is_transient` no longer calls a 503 on a change worth sending again.** The
  platform documents that a change answered 503 may or may not have happened,
  so an `UnavailableError` is transient only when its request was a `GET` or a
  `HEAD` — and one built without a `method` is treated as a change. A create,
  command, delete or secret change answered 503 needs a look at the current
  state first. The SDK's own `retries` already never replayed one.
- **`Computer.type()` returns the platform's `mechanism`** (`"physical"`,
  `"unicode"` or `"mixed"`, or `None`), and waits long enough for a Unicode
  request, which can take over a minute. Its docs used to say unmappable
  characters were skipped; the platform types Unicode text where it is
  supported and refuses it before typing anything where it is not.
- **Refusal words, documented as the platform has them.** `APIError.reason` is
  an open set: `contention` and `starting` are transient; `unavailable`,
  `unsupported`, `exists` and `revoked` are not; an unknown word falls back to
  the exception type. The `ConflictError` and `UnavailableError` docs no longer
  say nearly every 409 clears or that a 503 is simply worth retrying.
- **The command is `mandala-py`.** The package no longer installs `mandala`,
  which is the npm package's full CLI (`npm install -g mandala-computer`), with
  `login`, `computers`, `snapshots`, `templates` and `--json`. Both installed a
  `mandala`, and whichever came first on PATH won. `mandala-py` has the same
  commands as before: `terminal`, `scp`, `ssh`, `ssh-key`, `ssh-access`,
  `ssh-config` and `webhooks`. SSH config blocks written by either keep working.

## [0.5.0] — 2026-09-23

### Added

- **Secret bindings.** `computers.create(secrets=[...])` binds secrets from the
  account at create, each as an environment variable (`env`) or as a file under
  `/run/mandala-secrets/user/files` (`file`). `computer.secrets()` reads a
  computer's bindings with the `version` to send back, and
  `computer.set_secrets(bindings, version=...)` replaces them. A binding's
  `revision_id` is the revision last delivered: every start and restart
  delivers each secret's latest value, and a replaced value is also sent to a
  running computer bound to it as a file, asynchronously and on a best-effort
  basis. On the async client too.
- **Memory snapshot clone options.** `snapshots.clone(id, memory=False)` builds a
  memory snapshot's clone from its disk alone, as a fresh boot with its own
  network identity. `inherit_secrets=True` consents to resuming a memory
  snapshot of a computer that held secrets: the copy holds the same credentials.
  Both are keyword-only, and on the async client too.
- **`Computer.memory_dropped` and `memory_dropped_reason`.** On the computer a
  snapshot clone returns, they say when the session you asked for was not
  resumed and the computer was built from the disk instead (`"secrets"` or
  `"bindings unrecorded"`). Kept through `wait_until_built()`.
- **`client.computers.launch()`** creates a computer, starts it if needed and
  waits for its guest agent, in one call. It takes the create options, shares a
  180-second readiness budget after the create (`timeout=` to change it), never
  replays an admitted start, and leaves the computer in place on failure: the
  error keeps its type and carries the created computer's id.
- **SSH.** `client.ssh_keys.list()`, `.add(public_key, name=...)` and
  `.remove(key_id)` manage the account's keys, and `computer.ssh_access()` /
  `computer.set_ssh_access(enabled)` read and switch a computer's SSH, with new
  `SshKey` and `SshAccess` models. The CLI gains `mandala ssh --setup`,
  `mandala ssh-key`, `mandala ssh-access` and `mandala ssh-config`. On the async
  client too.
- **Saved credential profiles.** With no `api_key` and no `MANDALA_API_KEY`, a
  client now reads the profile the CLI's browser login saved in
  `~/.mandala/credentials.json`: `profile=`, then `MANDALA_PROFILE`, then the
  file's default. A saved key is bound to its stored base URL, and an invalid,
  unsafe or mismatched store fails locally. An explicit or environment key never
  touches the file.
- **Opt-in retries for safe reads.** `Client(retries={"idempotent": N})` retries
  GET and HEAD reads on connection failures and 502/503/504, with backoff and
  `Retry-After`. Off by default; mutations and the consuming output poll are
  always one attempt.
- **`client.account.read()`** returns a typed `AccountQuota`: the plan's
  instantaneous limits, usage and remaining room, keeping an unknown value
  distinct from zero.
- **Background executions by stable id.** A background handle carries an
  `execution_id` (`None` from an older daemon), and `computer.execution(id)` and
  `computer.execution_output(id, ...)` read its state and its output from
  offsets the caller owns, so several readers can follow one run without
  consuming each other's output or trusting a reusable PID.
- **Retained output and artifacts.** `exec(..., retain_output=True)` keeps a
  synchronous run's output and returns its `result_id`;
  `retain_execution_output(execution_id)` captures a background run's output.
  `result()`, `result_output()` and `delete_result()` read and remove it, and
  `publish_artifact()`, `artifact()`, `download_artifact()` (SHA-256 verified)
  and `delete_artifact()` handle files you choose to keep. Default `exec`
  behaviour is unchanged.
- **Error metadata.** API errors carry `request_id`, `allow` and
  `www_authenticate` when the response had them, and a 405 raises the new
  `MethodNotAllowedError` (an `APIError`).

### Changed

- **`mandala ssh` is real OpenSSH now; the old shell is `mandala terminal`.** In
  0.4.0 `mandala ssh <computer>` opened the websocket shell. That command is now
  `mandala terminal <computer> [--session NAME]`, unchanged, and `mandala ssh`
  execs the system `ssh` through the SSH gateway, which needs a registered key
  and SSH switched on for the computer (`mandala ssh --setup` does both). Scripts
  that called `mandala ssh` for a shell should call `mandala terminal`.

### Fixed

- **An error nested in a response body is classified by the real HTTP status**,
  keeping its message, reason and full body, and a failed agent run keeps the
  original error frame and its request id, on both clients.

### Documentation

- **Driving the computer agent from the OpenAI client.** The README shows the
  OpenAI-compatible `chat/completions` endpoint with the `openai` library,
  separate Mandala and Anthropic keys, and why its automatic retries should be
  off. The example is executed by the test suite.

### Internal

- The surface mirror tracks the platform's new routes and parameters (file
  browser, activity history, signals, secret bindings, snapshot clone options)
  as each lands, marked not yet wrapped until a client method exists.

## [0.4.0] — 2026-09-14

### Added

- **`Computer.read_text_file()` and `AsyncComputer.read_text_file()`** — the
  same request `read_file()` makes, decoded as UTF-8. `read_file()` stays the
  primitive and stays `bytes`, because a guest file is not promised to be text
  and decoding one that is not would put replacement characters at the SDK
  boundary for every caller. The decode is `errors="replace"`, on the same
  terms as `ExecResult.stdout_text`: the caller asked for text, and the bytes
  are one call away.

### Changed

- **An empty clipboard write now clears the selection** instead of being
  refused locally. `set_clipboard("")` is a thing the platform accepts and a
  thing callers want; refusing it here was this SDK inventing a rule.
- **`reason: "revoked"` is classified as permanent.** The platform added a
  fifth refusal word for the case where the authority a request arrived with no
  longer holds — suspended, demoted, removed, or a retired session — and it is
  the first of these words about the *caller* rather than about a computer.
  Nothing was broken before this: a 401 or 403 is none of the four transient
  classes, so an unrecognised word already answered `False` from
  `is_transient()`. What changes is that it is answered on purpose, so a future
  status for this refusal cannot quietly make a permission failure look
  replayable. The status still says what to do: 401 means present a credential
  again, 403 means the role changed and signing in again will not help.

### Fixed

- **A mid-run refusal no longer discards the partial agent run.** Authorization
  is rechecked before each further piece of work, so a non-streaming
  `agent()` can be stopped after steps have already run on the desktop and
  already cost model tokens — and the refusal body is the only place either is
  ever reported. Those steps and that usage now survive the error.
- **The documented install works on a Homebrew or distribution Python.** The
  README opened with `pip install mandala-computer`, which answers
  `externally-managed-environment` and installs nothing on the ordinary
  developer Mac (PEP 668). The install guidance now leads with a virtual
  environment rather than with a command that fails.

### Documentation

- **A run's steps are not its model calls.** Three places said they were and
  offered `max_steps` as a way to size Anthropic spend on that basis. The
  platform counts a step per *tool call* and encourages a model to ask for
  several actions in one reply, so one model call can spend several steps; a
  paused turn is resubmitted for tokens and no step; and a bash call or a
  cursor read takes no screenshot. A caller budgeting from the old sentence was
  wrong whichever way their run went. The README also now states the default,
  which nothing here did: omit `max_steps` and you get 20, and the ceiling
  is 100.
- Webhook idempotency and API usage guidance clarified, and the template
  section restored the two refusals on the custom-build path that never clear.

### Internal

No effect on the published surface, listed because it is most of the window.

- The drift check reads the platform's published **surface manifest** instead
  of scanning its TypeScript and Go as text. Eleven hundred lines of
  hand-written reader are gone, along with the class of defect they kept
  producing: a false all-clear, reporting the mirror in step because the scan
  had silently read nothing. The new reader fails closed on a manifest that is
  missing, unparseable, of an unknown version, or that names a key twice.
- Surface inventory parsing hardened in the same direction, before the scanner
  was retired.

[Unreleased]: https://github.com/mandalacomputer/python-sdk/compare/v0.38.1...HEAD
[0.38.1]: https://github.com/mandalacomputer/python-sdk/compare/v0.38.0...v0.38.1
[0.38.0]: https://github.com/mandalacomputer/python-sdk/compare/v0.37.0...v0.38.0
[0.37.0]: https://github.com/mandalacomputer/python-sdk/compare/v0.36.2...v0.37.0
[0.36.2]: https://github.com/mandalacomputer/python-sdk/compare/v0.36.1...v0.36.2
[0.36.1]: https://github.com/mandalacomputer/python-sdk/compare/v0.36.0...v0.36.1
[0.36.0]: https://github.com/mandalacomputer/python-sdk/compare/v0.35.0...v0.36.0
[0.35.0]: https://github.com/mandalacomputer/python-sdk/compare/v0.34.0...v0.35.0
[0.34.0]: https://github.com/mandalacomputer/python-sdk/compare/v0.33.0...v0.34.0
[0.33.0]: https://github.com/mandalacomputer/python-sdk/compare/v0.32.0...v0.33.0
[0.32.0]: https://github.com/mandalacomputer/python-sdk/compare/v0.31.0...v0.32.0
[0.31.0]: https://github.com/mandalacomputer/python-sdk/compare/v0.30.0...v0.31.0
[0.30.0]: https://github.com/mandalacomputer/python-sdk/compare/v0.29.0...v0.30.0
[0.29.0]: https://github.com/mandalacomputer/python-sdk/compare/v0.28.1...v0.29.0
[0.28.1]: https://github.com/mandalacomputer/python-sdk/compare/v0.28.0...v0.28.1
[0.28.0]: https://github.com/mandalacomputer/python-sdk/compare/v0.27.0...v0.28.0
[0.27.0]: https://github.com/mandalacomputer/python-sdk/compare/v0.26.0...v0.27.0
[0.26.0]: https://github.com/mandalacomputer/python-sdk/compare/v0.25.0...v0.26.0
[0.25.0]: https://github.com/mandalacomputer/python-sdk/compare/v0.24.0...v0.25.0
[0.24.0]: https://github.com/mandalacomputer/python-sdk/compare/v0.23.0...v0.24.0
[0.23.0]: https://github.com/mandalacomputer/python-sdk/compare/v0.22.0...v0.23.0
[0.22.0]: https://github.com/mandalacomputer/python-sdk/compare/v0.21.0...v0.22.0
[0.21.0]: https://github.com/mandalacomputer/python-sdk/compare/v0.20.0...v0.21.0
[0.20.0]: https://github.com/mandalacomputer/python-sdk/compare/v0.19.0...v0.20.0
[0.19.0]: https://github.com/mandalacomputer/python-sdk/compare/v0.18.0...v0.19.0
[0.18.0]: https://github.com/mandalacomputer/python-sdk/compare/v0.17.2...v0.18.0
[0.17.2]: https://github.com/mandalacomputer/python-sdk/compare/v0.17.0...v0.17.2
[0.17.0]: https://github.com/mandalacomputer/python-sdk/compare/v0.16.0...v0.17.0
[0.16.0]: https://github.com/mandalacomputer/python-sdk/compare/v0.15.0...v0.16.0
[0.15.0]: https://github.com/mandalacomputer/python-sdk/compare/v0.14.0...v0.15.0
[0.14.0]: https://github.com/mandalacomputer/python-sdk/compare/v0.13.1...v0.14.0
[0.13.1]: https://github.com/mandalacomputer/python-sdk/compare/v0.13.0...v0.13.1
[0.13.0]: https://github.com/mandalacomputer/python-sdk/compare/v0.12.0...v0.13.0
[0.12.0]: https://github.com/mandalacomputer/python-sdk/compare/v0.11.0...v0.12.0
[0.11.0]: https://github.com/mandalacomputer/python-sdk/compare/v0.10.0...v0.11.0
[0.10.0]: https://github.com/mandalacomputer/python-sdk/compare/v0.9.0...v0.10.0
[0.9.0]: https://github.com/mandalacomputer/python-sdk/compare/v0.8.0...v0.9.0
[0.8.0]: https://github.com/mandalacomputer/python-sdk/compare/v0.7.0...v0.8.0
[0.7.0]: https://github.com/mandalacomputer/python-sdk/compare/v0.6.0...v0.7.0
[0.6.0]: https://github.com/mandalacomputer/python-sdk/compare/v0.5.0...v0.6.0
[0.5.0]: https://github.com/mandalacomputer/python-sdk/compare/v0.4.0...v0.5.0
[0.4.0]: https://github.com/mandalacomputer/python-sdk/compare/v0.3.0...v0.4.0
