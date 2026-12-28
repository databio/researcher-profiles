"""The embedding backends: the models that turn text into vectors, local or remote.

Both are thin adapters over one vendored class, ``EmbedClient``
(``researcher_profiles/_vendor/embedclient``), which owns every HTTP, retry,
timeout and model-check detail. The default, ``fastembed:all-MiniLM-L6-v2``
(dim=384), runs locally through ONNX with no API key or network after the first
download. ``tei:`` sends the text to a Hugging Face Text Embeddings Inference
server (such as Embed API) that runs fastembed, so its vectors are stored under
the ``fastembed:`` label (:func:`stored_name_of`). ``st:`` is a label only:
older indexes carry it, and :func:`same_space` still treats it as the same
space (a build updates such an index in place and relabels it), but building
an ``st:`` backend gives the fastembed one. The label of
the backend used at build time is recorded in the index, and search uses an
encoder in the same space (:func:`same_space`, :func:`encoder_for`).
"""

import logging
import os
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Protocol, runtime_checkable

from .._vendor.embedclient import (
    EmbedClient,
    EmbedConfigError,
    EmbedError,
    EmbedInputError,
    EmbedModelMismatch,
    EmbedUnavailable,
    ServerInfo,
    reset_connections,
)

logger = logging.getLogger(__name__)


class MissingEmbeddingBackendError(RuntimeError):
    """Raised when the chosen embedding backend is not importable / usable."""


class EmbeddingBackendConfigError(MissingEmbeddingBackendError):
    """The backend is set up wrong: a missing or bad setting, a key the server
    rejects, a URL with no such model, or an input the server refuses. Retrying
    does not help; fix the settings (or the input)."""


class EmbeddingModelMismatchError(EmbeddingBackendConfigError):
    """The server serves another model, or vectors unlike the ones the index
    holds (other size, dtype or truncation)."""


class EmbeddingBackendUnavailableError(MissingEmbeddingBackendError):
    """The remote encoder cannot answer now: down, slow, busy, out of quota,
    or it returned garbage. Retrying later may help."""


@runtime_checkable
class EmbeddingBackend(Protocol):
    name: str
    dim: int

    def embed(self, texts: list[str]) -> list[list[float]]: ...


def _translate(error: EmbedError) -> MissingEmbeddingBackendError:
    """The backend error for an ``EmbedClient`` error.

    ``EmbedModelMismatch`` and ``EmbedConfigError`` keep their meaning.
    ``EmbedInputError`` (the server refused this input: 400, 413, 422) maps to
    ``EmbeddingBackendConfigError``, as a refused request always has: retrying
    the same text cannot help. ``EmbedQuotaExceeded`` is an ``EmbedUnavailable``
    and maps to ``EmbeddingBackendUnavailableError``: the key works, it just
    cannot answer until the quota resets.
    """
    if isinstance(error, EmbedModelMismatch):
        return EmbeddingModelMismatchError(str(error))
    if isinstance(error, (EmbedConfigError, EmbedInputError)):
        return EmbeddingBackendConfigError(str(error))
    if isinstance(error, EmbedUnavailable):
        return EmbeddingBackendUnavailableError(str(error))
    return MissingEmbeddingBackendError(str(error))


@contextmanager
def _mapped() -> Iterator[None]:
    """Re-raise any ``EmbedClient`` error as the backend error callers handle."""
    try:
        yield
    except EmbedError as e:
        raise _translate(e) from e


#: Ways to run the same float32 sentence-transformers weights: in process with
#: ONNX (fastembed), on a TEI server that runs fastembed (tei; TEIBackend.check()
#: refuses a server whose dtype or truncation differs), or the retired ``st``
#: label that older indexes still carry.
_SAME_WEIGHTS_PREFIXES = ("st", "fastembed", "tei")

_DEFAULT_DIMS = {
    "all-MiniLM-L6-v2": 384,
    "all-MiniLM-L12-v2": 384,
    "all-mpnet-base-v2": 768,
}


def same_space(encoder_name: str | None, index_spec: str | None) -> bool:
    """Whether a query from ``encoder_name`` may be compared with ``index_spec`` vectors.

    True when the names are equal, or when both are the same model under the
    ``st:``, ``fastembed:`` and ``tei:`` prefixes (the same weights; ``/match``
    already treats them as one space). A ``tei:`` encoder is compared with
    the ``fastembed:`` labels its vectors are stored under. Case and any
    ``org/`` before the model name are ignored.
    """
    if not encoder_name or not index_spec:
        return False
    if encoder_name == index_spec:
        return True

    def split(spec: str) -> tuple[str, str]:
        prefix, _, model = spec.partition(":")
        return prefix.lower(), model.split("/")[-1].lower()

    (pa, ma), (pb, mb) = split(encoder_name), split(index_spec)
    return pa in _SAME_WEIGHTS_PREFIXES and pb in _SAME_WEIGHTS_PREFIXES and ma == mb and bool(ma)


#: Batch size for fastembed backends given none. ``None`` keeps fastembed's
#: own (256), which peaks near 4.7 GB on abstract-length texts. Set with
#: :func:`set_fastembed_batch_size`; it reaches every backend the SDK builds.
_FASTEMBED_BATCH_SIZE: int | None = None


def set_fastembed_batch_size(batch_size: int | None) -> None:
    """Set the process-wide fastembed batch size; ``None`` restores fastembed's."""
    global _FASTEMBED_BATCH_SIZE
    if batch_size is not None and batch_size < 1:
        raise ValueError(f"batch_size must be a positive integer, got {batch_size!r}")
    _FASTEMBED_BATCH_SIZE = batch_size


#: Wanted state of onnxruntime's CPU memory arena for fastembed models. ``None``
#: keeps onnxruntime's default (on). Set with :func:`set_fastembed_mem_arena`.
_FASTEMBED_MEM_ARENA: bool | None = None


def set_fastembed_mem_arena(enabled: bool | None) -> None:
    """Turn onnxruntime's CPU memory arena on or off for fastembed models.

    The arena is a private pool that grows to fit the largest batch the model
    has run and never shrinks, so a long-running process that embeds one big
    batch keeps that memory for life. Off returns it after each batch, at a
    small speed cost. ``None`` keeps onnxruntime's default (on). Applies to
    models loaded after the call (``EmbedClient``'s ``enable_cpu_mem_arena``).
    """
    global _FASTEMBED_MEM_ARENA
    _FASTEMBED_MEM_ARENA = enabled


class FastEmbedBackend:
    """Local ONNX backend via fastembed, through ``EmbedClient(mode="local")``.

    About 175 MB installed instead of about 6 GB, so a local encoder fits in a
    container. ``tei:`` writes the same ``fastembed:`` label, because Embed API
    runs fastembed. The model is loaded once per process (by the client).
    """

    def __init__(self, model_name: str = "all-MiniLM-L6-v2", batch_size: int | None = None):
        self.model_name = model_name
        self.name = f"fastembed:{model_name}"
        self.dim = _DEFAULT_DIMS.get(model_name.split("/")[-1], 384)
        #: Texts per ONNX batch. ``None`` falls back to the process-wide
        #: :func:`set_fastembed_batch_size`, then to fastembed's own (256).
        self.batch_size = batch_size
        self._clients: dict[tuple[int | None, bool | None], EmbedClient] = {}

    def _client(self) -> EmbedClient:
        # The process-wide size is read at embed time, as it always was; a client
        # is built (no I/O, the model is cached process-wide) per distinct size.
        size = self.batch_size or _FASTEMBED_BATCH_SIZE
        key = (size, _FASTEMBED_MEM_ARENA)
        client = self._clients.get(key)
        if client is None:
            with _mapped():
                client = EmbedClient(
                    self.model_name,
                    mode="local",
                    batch_size=size,
                    enable_cpu_mem_arena=_FASTEMBED_MEM_ARENA,
                )
            self._clients[key] = client
        return client

    def embed(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        with _mapped():
            vectors = self._client().embed(texts)
        self.dim = len(vectors[0])
        return vectors


class TEIBackend:
    """Remote encoder over the Hugging Face Text Embeddings Inference (TEI) API.

    An adapter over ``EmbedClient`` (remote mode). Embed API runs fastembed's
    TextEmbedding with the same model files, so vectors are stored under
    ``stored_name`` (``fastembed:<model>``) while ``name`` (``tei:<model>``) is
    what config and logs show. Never falls back to a local model. The
    constructor does no network I/O.

    The URL and key come from the arguments or from ``EMBEDDING_URL`` (the
    service root; or ``EMBEDDING_DENSE_URL``, the full base of this model) and
    ``EMBEDDING_API_KEY``, never from a spec dict (a spec can come from a
    profile document). A one-text call is a query and gets ``query_timeout``
    (5 s unless ``EMBEDDING_QUERY_TIMEOUT`` or the argument says otherwise);
    longer calls get ``timeout`` (60 s, ``EMBEDDING_TIMEOUT``).
    """

    #: Tokens fastembed truncates at; check() refuses a server that differs.
    #: Models not listed here are not checked.
    _MAX_INPUT_TOKENS = {"all-MiniLM-L6-v2": 256}

    def __init__(
        self,
        model_name: str = "all-MiniLM-L6-v2",
        *,
        url: str | None = None,
        api_key: str | None = None,
        timeout: float | None = None,
        query_timeout: float | None = None,
        dim: int | None = None,
    ):
        short = model_name.split("/")[-1]
        table = _DEFAULT_DIMS.get(short)
        self.model_name = model_name
        self.name = f"tei:{model_name}"
        self.dim = dim or table or 384
        with _mapped():
            self._client = EmbedClient.from_env(
                model_name,
                mode="remote",  # EMBEDDING_MODE must not turn a tei: backend local
                url=url,
                api_key=api_key,
                timeout=timeout,
                query_timeout=query_timeout,
                expected_dim=dim or table,
                max_input_length=self._MAX_INPUT_TOKENS.get(short),  # None skips the check
            )
        #: The label written next to this backend's vectors: what
        #: ``FastEmbedBackend(model_name)`` writes, since the server runs fastembed.
        self.stored_name = self._client.stored_name

    @property
    def url(self) -> str:
        return self._client.base_url

    @property
    def timeout(self) -> float:
        return self._client.timeout

    @property
    def query_timeout(self) -> float:
        return self._client.query_timeout

    def __repr__(self) -> str:
        return f"TEIBackend({self.name!r}, url={self.url!r})"

    def embed(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        with _mapped():
            if len(texts) == 1:
                out = [self._client.embed_query(texts[0])]
            else:
                out = self._client.embed(list(texts))
        self.dim = len(out[0])
        return out

    def check(self) -> ServerInfo | None:
        """The startup check: the model, dtype, truncation and a probe's vector size.

        Returns ``None`` (after a WARNING) when the server cannot be reached,
        is busy or out of quota, so a service can start degraded. Raises
        :class:`EmbeddingBackendConfigError` on a rejected key or a URL with no
        model, and :class:`EmbeddingModelMismatchError` when the server answers
        with another model or vectors unlike the index's.
        """
        try:
            info = self._client.check()
        except EmbedUnavailable as e:
            logger.warning(
                "Embed API at %s is unreachable at startup (%s); embedding calls will "
                "fail until it is back",
                self.url,
                e,
            )
            return None
        except EmbedError as e:
            raise _translate(e) from e
        if info.dim:
            self.dim = info.dim
        logger.info(
            "tei backend ready: %s serves %s (%s, %s-d, max_input_length %s)",
            self.url,
            info.model,
            info.dtype or "dtype unknown",
            self.dim,
            info.max_input_length,
        )
        return info


def reset_tei_connections() -> None:
    """Close and forget every shared client of the embedding service, and any remembered error.

    For tests and shutdown; a host normally never needs it.
    """
    reset_connections()


def get_backend(spec: str | dict | None, *, batch_size: int | None = None) -> EmbeddingBackend:
    """Instantiate a backend from a spec.

    Accepted forms:

    - ``"fastembed:all-MiniLM-L6-v2"`` -> FastEmbedBackend
    - ``"st:all-MiniLM-L6-v2"`` -> FastEmbedBackend (the same weights; ``st:`` is
      only a label older indexes carry)
    - ``"tei:all-MiniLM-L6-v2"`` -> TEIBackend (URL and key from the environment)
    - ``{"backend": "fastembed", "model": "...", "dim": 384}`` -> full override
    - ``{"backend": "tei", "model": "...", "dim": ..., "timeout": ...,
      "query_timeout": ...}`` -> TEIBackend; a tei dict may not carry ``url`` or
      ``api_key`` (``ValueError``), because a spec can come from a profile document
    - ``None`` -> package default (``fastembed:all-MiniLM-L6-v2``)

    ``batch_size`` (or a dict spec's ``"batch_size"``) applies only to the
    local fastembed backend (and ``st:``); setting it for ``tei`` raises
    ``ValueError``, since the client batches remote calls itself.
    """
    from ..utils.const import DEFAULT_BACKEND_SPEC

    if spec is None:
        spec = DEFAULT_BACKEND_SPEC
    if isinstance(spec, dict) and batch_size is None:
        batch_size = spec.get("batch_size")
    kind = spec.get("backend") if isinstance(spec, dict) else str(spec).partition(":")[0]
    if batch_size is not None and kind not in ("fastembed", "st"):
        raise ValueError(
            f"batch_size is only supported by the fastembed backend, not {kind!r}: "
            "the remote client batches itself"
        )

    if isinstance(spec, dict):
        model = spec.get("model") or "all-MiniLM-L6-v2"
        dim = spec.get("dim")
        if kind in ("st", "fastembed"):
            backend = FastEmbedBackend(model, batch_size=batch_size)
            if dim is not None:
                backend.dim = int(dim)
            return backend
        if kind == "tei":
            if "url" in spec or "api_key" in spec:
                raise ValueError(
                    "a tei spec may not carry url or api_key: specs can come from profile "
                    "documents; set EMBEDDING_URL / EMBEDDING_API_KEY"
                )
            return TEIBackend(
                model,
                timeout=spec.get("timeout"),
                query_timeout=spec.get("query_timeout"),
                dim=int(dim) if dim is not None else None,
            )
        raise ValueError(f"unknown backend kind: {kind!r}")

    if not isinstance(spec, str) or ":" not in spec:
        raise ValueError(f"backend spec must look like 'kind:model', got {spec!r}")
    kind, _, model = spec.partition(":")
    if kind in ("st", "fastembed"):
        return FastEmbedBackend(model, batch_size=batch_size)
    if kind == "tei":
        return TEIBackend(model)
    raise ValueError(f"unknown backend kind: {kind!r}")


def stored_name_of(backend) -> str:
    """The label written next to vectors this backend makes.

    ``backend.stored_name`` when it has one (TEIBackend: ``fastembed:<model>``,
    since Embed API runs fastembed), else ``backend.name``. Every writer of a
    backend label goes through this; reads compare labels with same_space().
    """
    return getattr(backend, "stored_name", None) or backend.name


def encoder_for(index_spec: str) -> EmbeddingBackend:
    """The encoder this process uses for vectors stored under ``index_spec``.

    ``RESEARCHER_PROFILES_EMBEDDING_BACKEND`` names the encoder this process
    runs; when it is in the same space as ``index_spec`` it wins, so a ``tei:``
    process searches a ``fastembed:`` index without loading fastembed.
    Otherwise the index's own backend is built.
    """
    env = os.environ.get("RESEARCHER_PROFILES_EMBEDDING_BACKEND")
    if env and same_space(env, index_spec):
        return get_backend(env)
    return get_backend(index_spec)


def check_backend(backend) -> bool:
    """Run ``backend.check()`` when it has one (remote backends). False when the
    server could not be reached (a WARNING was logged); True otherwise. Raises
    EmbeddingBackendConfigError / EmbeddingModelMismatchError when it answers but is wrong."""
    check = getattr(backend, "check", None)
    return True if check is None else check() is not None
