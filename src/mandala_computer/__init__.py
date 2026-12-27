"""Python SDK for Mandala Computer — cloud desktops for AI agents.

    from mandala_computer import Client

    client = Client()                                   # MANDALA_API_KEY
    with client.computers.ephemeral(template="base") as c:
        c.wait_for_guest()
        c.open("https://example.com")           # on the screen, not as root
        png = c.screenshot()
        c.click(640, 400)
        c.type("hello")

``AsyncClient`` mirrors it method for method:

    from mandala_computer import AsyncClient

    async with AsyncClient() as client:
        async with client.computers.ephemeral(template="base") as c:
            await c.wait_for_guest()
            png = await c.screenshot()

This binds only to the platform's curated ``/api/v1`` surface, never to the
hypervisor daemon's own routes — see the README for why that boundary exists.
"""

from __future__ import annotations

from collections.abc import Mapping

import httpx

from ._agent import (
    AgentDone,
    AgentEvent,
    AgentFailed,
    AgentMessage,
    AgentProvider,
    AgentResult,
    AgentStep,
    AgentStepEvent,
    AgentText,
    AgentUsage,
)
from ._agent_records import (
    AgentRun,
    AgentRunError,
    AgentRunPage,
    AgentRunStatus,
    AgentThread,
    AgentThreadPage,
    AgentThreadSummary,
    AgentThreadTurn,
)
from ._artifacts import Artifact, ArtifactAssociation
from ._async_computer import AsyncBackgroundCommand, AsyncComputer
from ._async_resources import (
    AsyncAccount,
    AsyncAgentRuns,
    AsyncAgentThreads,
    AsyncApiKeys,
    AsyncAuditLog,
    AsyncBuilds,
    AsyncComputers,
    AsyncCredentialGatewayResource,
    AsyncCredits,
    AsyncMoves,
    AsyncOperations,
    AsyncPublicUrlsResource,
    AsyncSecrets,
    AsyncSizes,
    AsyncSnapshots,
    AsyncSshKeys,
    AsyncTemplates,
    AsyncUsage,
    AsyncWebhooks,
    AsyncWorkspaces,
)
from ._async_schedules import AsyncAgentSchedules
from ._browser_connection import BrowserConnection, BrowserSessionLease, BrowserSessionPolicy
from ._client import DEFAULT_BASE_URL, DEFAULT_TIMEOUT, AsyncTransport, Transport
from ._computer import SCREEN_HEIGHT, SCREEN_WIDTH, BackgroundCommand, Computer
from ._events import (
    CHANNEL_EVENT_TYPES,
    DESKTOP_EVENT_TYPES,
    GUEST_EVENT_TYPES,
    STREAM_FRAME_TYPES,
    WATCH_EVENT_TYPE,
    AsyncEventStream,
    ComputerEvent,
    EventStream,
    Hello,
    WatchedTree,
)
from ._exceptions import (
    APIError,
    AuthenticationError,
    ComputerNotRunningError,
    ConflictError,
    ConnectionError,
    ConnectionInterruptedError,
    CreateOnlyConflictError,
    FileExistsError,
    FileTooLargeError,
    GatewayTimeoutError,
    InputBatchError,
    InsufficientBalanceError,
    InsufficientCreditsError,
    MandalaError,
    MethodNotAllowedError,
    ModelProviderError,
    MoveRequiredError,
    NotFoundError,
    OperationFailedError,
    OriginResponseError,
    OriginTLSError,
    OriginUnreachableError,
    OutcomeUnknownError,
    PermissionDeniedError,
    PlanLimitError,
    RangeNotSatisfiableError,
    RateLimitError,
    RequestTimeoutError,
    TimeoutError,
    UnavailableError,
    is_transient,
    suspend_not_started,
    trial_unavailable,
)
from ._executions import ExecutionMetadata, ExecutionOutput
from ._models import (
    NO_BROWSER_PROXY,
    AccountCapabilities,
    AccountClosure,
    AccountClosureCancelled,
    AccountCompleteness,
    AccountLimits,
    AccountPerComputer,
    AccountPlan,
    AccountPolicy,
    AccountQuota,
    AccountRemaining,
    AccountUsage,
    Activity,
    ActivityHealth,
    ActivityPage,
    ActivityResults,
    ApiKey,
    ApiKeyCreated,
    ApiKeyRevoked,
    AuditActor,
    AuditEntry,
    AuditGap,
    AuditLogExport,
    AuditLogPage,
    BrowserProxy,
    BrowserProxyArgs,
    BuildProgress,
    BuildStep,
    ComputerDeletion,
    ComputerUsage,
    CredentialGatewayBinding,
    CreditEntry,
    CreditGrant,
    CreditLot,
    CreditReport,
    DirectoryEntry,
    EgressProxy,
    EgressProxyArgs,
    EgressProxyLastError,
    ExecResult,
    ExecStatus,
    FilePart,
    GuestDirectory,
    GuestTokenSetting,
    GuestTokenSettingChange,
    HostPaused,
    InputBatchActionResult,
    InputBatchResult,
    InputBatchScreenshot,
    InputContext,
    InputWaitFor,
    LifecycleAck,
    Listing,
    Move,
    NoBrowserProxy,
    OpenAIActionObject,
    OpenAIButton,
    OpenAIComputerAction,
    OpenAIPoint,
    Operation,
    OperationError,
    OperationPage,
    OutOfMemory,
    PageContext,
    PageElement,
    PublicUrl,
    PublicUrls,
    PublishedTemplate,
    Retention,
    RetiredTemplates,
    RevokedKeyPublicUrl,
    RevokedKeyWebhook,
    Schedule,
    ScreenshotInfo,
    Secret,
    SecretBinding,
    SecretBindingArgs,
    SecretBindings,
    SecretLimits,
    SecretList,
    SecretsReceipt,
    SignalPage,
    Size,
    Snapshot,
    SnapshotHoldings,
    SnapshotPurge,
    SshAccess,
    SshKey,
    SshKeyChallenge,
    Template,
    TemplateBuild,
    TemplateCheck,
    TypeResult,
    UsagePeriod,
    UsageReport,
    UsageTotals,
    VncConnect,
    WaitForRegion,
    Webhook,
    WebhookCreated,
    WebhookDelivery,
    WebhookLastError,
    Whoami,
    WhoamiAccount,
    WhoamiUser,
    WhoamiWorkspace,
    Window,
    WindowResult,
    Workspace,
    WorkspaceDeleted,
    WorkspaceMember,
)
from ._resources import (
    Account,
    AgentRuns,
    AgentThreads,
    ApiKeys,
    AuditLog,
    Builds,
    Computers,
    CredentialGatewayResource,
    Credits,
    Moves,
    Operations,
    PublicUrlsResource,
    Secrets,
    Sizes,
    Snapshots,
    SshKeys,
    Templates,
    Usage,
    Webhooks,
    Workspaces,
)
from ._results import (
    ArtifactListing,
    BackgroundResult,
    ResultDiagnostic,
    ResultObservation,
    ResultOutput,
    ResultPrefix,
    ResultStream,
    RetainedArtifactEntry,
    RetainedQuota,
    RetainedResult,
    RetainedResultEntry,
    RetainedResultListing,
    RetainedUsage,
    RetainOutputOptions,
    SynchronousResult,
    SynchronousResultPrefix,
)
from ._schedules import AgentSchedule, AgentScheduleFire, AgentSchedulePage, AgentSchedules
from ._socket_auth import SocketTarget
from ._uploads import FileUpload, UploadInterruptedError
from ._webhooks import REPLAY_WINDOW_S, verify

__version__ = "0.38.0"


__all__ = [
    "CHANNEL_EVENT_TYPES",
    "DEFAULT_BASE_URL",
    "DESKTOP_EVENT_TYPES",
    "GUEST_EVENT_TYPES",
    "NO_BROWSER_PROXY",
    "REPLAY_WINDOW_S",
    "SCREEN_HEIGHT",
    "SCREEN_WIDTH",
    "STREAM_FRAME_TYPES",
    "WATCH_EVENT_TYPE",
    "APIError",
    "Account",
    "AccountCapabilities",
    "AccountClosure",
    "AccountClosureCancelled",
    "AccountCompleteness",
    "AccountLimits",
    "AccountPerComputer",
    "AccountPlan",
    "AccountPolicy",
    "AccountQuota",
    "AccountRemaining",
    "AccountUsage",
    "Activity",
    "ActivityHealth",
    "ActivityPage",
    "ActivityResults",
    "AgentDone",
    "AgentEvent",
    "AgentFailed",
    "AgentMessage",
    "AgentProvider",
    "AgentResult",
    "AgentRun",
    "AgentRunError",
    "AgentRunPage",
    "AgentRunStatus",
    "AgentSchedule",
    "AgentScheduleFire",
    "AgentSchedulePage",
    "AgentStep",
    "AgentStepEvent",
    "AgentText",
    "AgentThread",
    "AgentThreadPage",
    "AgentThreadSummary",
    "AgentThreadTurn",
    "AgentUsage",
    "ApiKey",
    "ApiKeyCreated",
    "ApiKeyRevoked",
    "Artifact",
    "ArtifactAssociation",
    "ArtifactListing",
    "AsyncAccount",
    "AsyncAuditLog",
    "AsyncBackgroundCommand",
    "AsyncClient",
    "AsyncComputer",
    "AsyncCredits",
    "AsyncEventStream",
    "AuditActor",
    "AuditEntry",
    "AuditGap",
    "AuditLog",
    "AuditLogExport",
    "AuditLogPage",
    "AuthenticationError",
    "BackgroundCommand",
    "BackgroundResult",
    "BrowserConnection",
    "BrowserProxy",
    "BrowserProxyArgs",
    "BrowserSessionLease",
    "BrowserSessionPolicy",
    "BuildProgress",
    "BuildStep",
    "Client",
    "Computer",
    "ComputerDeletion",
    "ComputerEvent",
    "ComputerNotRunningError",
    "ComputerUsage",
    "ConflictError",
    "ConnectionError",
    "ConnectionInterruptedError",
    "CreateOnlyConflictError",
    "CredentialGatewayBinding",
    "CreditEntry",
    "CreditGrant",
    "CreditLot",
    "CreditReport",
    "Credits",
    "DirectoryEntry",
    "EgressProxy",
    "EgressProxyArgs",
    "EgressProxyLastError",
    "EventStream",
    "ExecResult",
    "ExecStatus",
    "ExecutionMetadata",
    "ExecutionOutput",
    "FileExistsError",
    "FilePart",
    "FileTooLargeError",
    "FileUpload",
    "GatewayTimeoutError",
    "GuestDirectory",
    "GuestTokenSetting",
    "GuestTokenSettingChange",
    "Hello",
    "HostPaused",
    "InputBatchActionResult",
    "InputBatchError",
    "InputBatchResult",
    "InputBatchScreenshot",
    "InputContext",
    "InputWaitFor",
    "InsufficientBalanceError",
    "InsufficientCreditsError",
    "LifecycleAck",
    "Listing",
    "MandalaError",
    "MethodNotAllowedError",
    "ModelProviderError",
    "Move",
    "MoveRequiredError",
    "NoBrowserProxy",
    "NotFoundError",
    "OpenAIActionObject",
    "OpenAIButton",
    "OpenAIComputerAction",
    "OpenAIPoint",
    "Operation",
    "OperationError",
    "OperationFailedError",
    "OperationPage",
    "OriginResponseError",
    "OriginTLSError",
    "OriginUnreachableError",
    "OutOfMemory",
    "OutcomeUnknownError",
    "PageContext",
    "PageElement",
    "PermissionDeniedError",
    "PlanLimitError",
    "PublicUrl",
    "PublicUrls",
    "PublishedTemplate",
    "RangeNotSatisfiableError",
    "RateLimitError",
    "RequestTimeoutError",
    "ResultDiagnostic",
    "ResultObservation",
    "ResultOutput",
    "ResultPrefix",
    "ResultStream",
    "RetainOutputOptions",
    "RetainedArtifactEntry",
    "RetainedQuota",
    "RetainedResult",
    "RetainedResultEntry",
    "RetainedResultListing",
    "RetainedUsage",
    "Retention",
    "RetiredTemplates",
    "RevokedKeyPublicUrl",
    "RevokedKeyWebhook",
    "Schedule",
    "ScreenshotInfo",
    "Secret",
    "SecretBinding",
    "SecretBindingArgs",
    "SecretBindings",
    "SecretLimits",
    "SecretList",
    "SecretsReceipt",
    "SignalPage",
    "Size",
    "Snapshot",
    "SnapshotHoldings",
    "SnapshotPurge",
    "SocketTarget",
    "SshAccess",
    "SshKey",
    "SshKeyChallenge",
    "SynchronousResult",
    "SynchronousResultPrefix",
    "Template",
    "TemplateBuild",
    "TemplateCheck",
    "TimeoutError",
    "TypeResult",
    "UnavailableError",
    "UploadInterruptedError",
    "UsagePeriod",
    "UsageReport",
    "UsageTotals",
    "VncConnect",
    "WaitForRegion",
    "WatchedTree",
    "Webhook",
    "WebhookCreated",
    "WebhookDelivery",
    "WebhookLastError",
    "Whoami",
    "WhoamiAccount",
    "WhoamiUser",
    "WhoamiWorkspace",
    "Window",
    "WindowResult",
    "Workspace",
    "WorkspaceDeleted",
    "WorkspaceMember",
    "__version__",
    "is_transient",
    "suspend_not_started",
    "trial_unavailable",
    "verify",
]


class Client:
    """Entry point to the Mandala Computer API.

    :param api_key: defaults to ``MANDALA_API_KEY``, then the saved credential file.
    :param profile: saved profile, otherwise ``MANDALA_PROFILE`` or the file default.
    :param base_url: with a key, defaults to ``MANDALA_BASE_URL``, then the public API;
        with a saved profile, an override must match its stored base.
    :param user_agent: your own product token, such as ``"my-app/1.2"``, appended to
        the ``User-Agent`` every request carries:
        ``mandala-computer-py/<version> python/<version> httpx/<version>``. It
        replaces httpx's default, including one set on ``http_client``.
    """

    def __init__(
        self,
        api_key: str | None = None,
        *,
        base_url: str | None = None,
        profile: str | None = None,
        timeout: float = DEFAULT_TIMEOUT,
        http_client: httpx.Client | None = None,
        retries: Mapping[str, int] | None = None,
        user_agent: str | None = None,
    ) -> None:
        self._t = Transport(
            api_key,
            base_url=base_url,
            profile=profile,
            timeout=timeout,
            client=http_client,
            retries=retries,
            user_agent=user_agent,
            product=f"mandala-computer-py/{__version__}",
        )
        self.account = Account(self._t)
        self.agent_runs = AgentRuns(self._t)
        self.agent_schedules = AgentSchedules(self._t)
        self.agent_threads = AgentThreads(self._t)
        self.builds = Builds(self._t)
        self.computers = Computers(self._t)
        self.credits = Credits(self._t)
        self.moves = Moves(self._t)
        self.operations = Operations(self._t)
        self.public_urls = PublicUrlsResource(self._t)
        self.credential_gateway = CredentialGatewayResource(self._t)
        self.snapshots = Snapshots(self._t)
        self.templates = Templates(self._t)
        self.sizes = Sizes(self._t)
        self.usage = Usage(self._t)
        self.webhooks = Webhooks(self._t)
        self.ssh_keys = SshKeys(self._t)
        self.secrets = Secrets(self._t)
        self.api_keys = ApiKeys(self._t)
        self.workspaces = Workspaces(self._t)

    @property
    def base_url(self) -> str:
        return self._t.base_url

    def close(self) -> None:
        self._t.close()

    # typing.Self is 3.11+; the floor here is 3.10, so name the class instead.
    def __enter__(self) -> Client:  # noqa: PYI034
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


class AsyncClient:
    """Entry point to the Mandala Computer API, driven with ``await``.

    Same arguments and behaviour as :class:`Client`; every method that performs
    IO is a coroutine.

    :param api_key: defaults to ``MANDALA_API_KEY``, then the saved credential file.
    :param profile: saved profile, otherwise ``MANDALA_PROFILE`` or the file default.
    :param base_url: with a key, defaults to ``MANDALA_BASE_URL``, then the public API;
        with a saved profile, an override must match its stored base.
    """

    def __init__(
        self,
        api_key: str | None = None,
        *,
        base_url: str | None = None,
        profile: str | None = None,
        timeout: float = DEFAULT_TIMEOUT,
        http_client: httpx.AsyncClient | None = None,
        retries: Mapping[str, int] | None = None,
        user_agent: str | None = None,
    ) -> None:
        self._t = AsyncTransport(
            api_key,
            base_url=base_url,
            profile=profile,
            timeout=timeout,
            client=http_client,
            retries=retries,
            user_agent=user_agent,
            product=f"mandala-computer-py/{__version__}",
        )
        self.account = AsyncAccount(self._t)
        self.agent_runs = AsyncAgentRuns(self._t)
        self.agent_schedules = AsyncAgentSchedules(self._t)
        self.agent_threads = AsyncAgentThreads(self._t)
        self.builds = AsyncBuilds(self._t)
        self.computers = AsyncComputers(self._t)
        self.credits = AsyncCredits(self._t)
        self.moves = AsyncMoves(self._t)
        self.operations = AsyncOperations(self._t)
        self.public_urls = AsyncPublicUrlsResource(self._t)
        self.credential_gateway = AsyncCredentialGatewayResource(self._t)
        self.snapshots = AsyncSnapshots(self._t)
        self.templates = AsyncTemplates(self._t)
        self.sizes = AsyncSizes(self._t)
        self.usage = AsyncUsage(self._t)
        self.webhooks = AsyncWebhooks(self._t)
        self.ssh_keys = AsyncSshKeys(self._t)
        self.secrets = AsyncSecrets(self._t)
        self.api_keys = AsyncApiKeys(self._t)
        self.workspaces = AsyncWorkspaces(self._t)

    @property
    def base_url(self) -> str:
        return self._t.base_url

    async def aclose(self) -> None:
        await self._t.aclose()

    async def __aenter__(self) -> AsyncClient:  # noqa: PYI034
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()
