"""Safe, non-overwriting publication of output files.

Every output (preprocessed WAV, transcript JSON) follows the same procedure:

1. Validate the destination: required extension, existing parent directory, nothing at the
   destination (including a dangling symbolic link), and not the same file as an input.
2. Write the content to a hidden temporary file in the destination directory
   (``.<stem>.<random>.partial<suffix>``), created exclusively.
3. Validate the written content.
4. Publish with an atomic hard link, which the operating system refuses if anything
   already exists at the destination, even if it was created after step 1. There is no
   fallback: ``rename``/``replace`` could overwrite, so on file systems without hard
   links publication fails closed with :class:`OutputPublicationError`.
5. Always remove the temporary file, on success, failure and interruption.
"""

import errno
import os
import uuid
from collections.abc import Callable
from pathlib import Path

from audio_processor.errors import OutputExistsError, OutputFileError, OutputPublicationError

#: errno values meaning the file system does not support hard links.
HARD_LINK_UNSUPPORTED_ERRNOS: frozenset[int] = frozenset(
    {errno.EPERM, errno.ENOTSUP, errno.EOPNOTSUPP, errno.ENOSYS}
)


def validate_new_output_path(
    output_path: Path, *, suffix: str, inputs: tuple[Path, ...] = ()
) -> None:
    """Check that ``output_path`` can receive a new file. Messages use file names only.

    Raises:
        OutputFileError: Wrong extension, missing directory, or same path as an input.
        OutputExistsError: Something already exists at ``output_path``.
    """
    if output_path.suffix.lower() != suffix:
        raise OutputFileError(f"Output file must have a {suffix} extension: {output_path.name}")
    for input_path in inputs:
        if _same_location(input_path, output_path):
            raise OutputFileError(
                f"Output must not be the same file as the input: {output_path.name}"
            )
    if output_path.exists() or output_path.is_symlink():
        raise OutputExistsError(
            f"Output file already exists and will not be overwritten: {output_path.name}"
        )
    if not output_path.parent.is_dir():
        raise OutputFileError(f"Output directory does not exist for: {output_path.name}")


def _same_location(first: Path, second: Path) -> bool:
    try:
        if first.exists() and second.exists():
            return first.samefile(second)
    except OSError:
        return False
    return first.resolve() == second.resolve()


def temporary_path_for(output_path: Path) -> Path:
    """A unique hidden temporary path next to ``output_path`` (same file system)."""
    return (
        output_path.parent / f".{output_path.stem}.{uuid.uuid4().hex}.partial{output_path.suffix}"
    )


def publish_without_overwrite(temporary_path: Path, output_path: Path) -> None:
    """Publish ``temporary_path`` at ``output_path`` atomically, never replacing a file.

    Raises:
        OutputExistsError: Something exists at ``output_path`` (even if created concurrently).
        OutputPublicationError: The hard link could not be created (for example, the file
            system does not support hard links). Nothing is published.
    """
    try:
        os.link(temporary_path, output_path)
    except FileExistsError as error:
        raise OutputExistsError(
            f"Output file already exists and will not be overwritten: {output_path.name}"
        ) from error
    except OSError as error:
        reason = errno.errorcode.get(error.errno or 0, "unknown error")
        hint = (
            " The output directory's file system does not support hard links, which are "
            "required for safe, non-overwriting output. Choose an output directory on a local "
            "file system such as APFS or ext4."
            if error.errno in HARD_LINK_UNSUPPORTED_ERRNOS
            else ""
        )
        raise OutputPublicationError(
            f"Output file could not be published safely: {output_path.name} ({reason}).{hint}"
        ) from error


def write_new_file(
    output_path: Path,
    content: bytes,
    *,
    validate: Callable[[bytes], None] | None = None,
    on_published: Callable[[], None] | None = None,
) -> None:
    """Write ``content`` to a new file at ``output_path`` without ever overwriting.

    The bytes are written to an exclusive temporary file and flushed to disk, read back
    and passed to ``validate`` (which raises to reject them), then published with
    :func:`publish_without_overwrite`. ``on_published`` is called once the atomic link to
    ``output_path`` exists, so callers can record that *this* call published the file
    (rather than inferring it from the destination existing). The temporary file is
    always removed.
    """
    temporary_path = temporary_path_for(output_path)
    try:
        with temporary_path.open("xb") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        if validate is not None:
            validate(temporary_path.read_bytes())
        publish_without_overwrite(temporary_path, output_path)
        if on_published is not None:
            on_published()
    finally:
        temporary_path.unlink(missing_ok=True)
