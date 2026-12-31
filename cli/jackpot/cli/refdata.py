"""``jackpot refdata``: list, fetch, verify and register reference databases."""

from __future__ import annotations

import contextlib
import hashlib
import os
import shutil
import subprocess  # nosec B404 — fixed-argv zstd, no shell
import tarfile
import tempfile
from collections.abc import Iterator
from pathlib import Path, PurePosixPath

import click
import httpx
import jackpot_refdata


def _size(num_bytes: int) -> str:
    value = float(num_bytes)
    for unit in ("B", "kB", "MB"):
        if value < 1000:
            return f"{value:.1f} {unit}"
        value /= 1000
    return f"{value:.1f} GB"


def _require_https(request: httpx.Request) -> None:
    # A request hook, so it also sees every redirect before it is followed.
    if request.url.scheme != "https":
        raise click.ClickException(f"Refusing a download that is not HTTPS: {request.url}")


def _download(
    client: httpx.Client, download: jackpot_refdata.Download, dest: Path, mirror: str | None
) -> None:
    url = f"{mirror.rstrip('/')}/{download.filename}" if mirror else download.url
    algorithm, _, expected = download.checksum.partition(":")
    digest = hashlib.new(algorithm)
    with client.stream("GET", url) as response:
        response.raise_for_status()
        with dest.open("wb") as out:
            for chunk in response.iter_raw(1 << 20):
                digest.update(chunk)
                out.write(chunk)
    if digest.hexdigest() != expected:
        raise click.ClickException(
            f"Checksum mismatch for {url}: expected {algorithm} {expected}, "
            f"got {digest.hexdigest()}. Nothing was installed."
        )


@contextlib.contextmanager
def _open_tar(archive: Path) -> Iterator[tarfile.TarFile]:
    """The archive as a tar stream. Python 3.12 has no zstd, so ``zstd`` unpacks it."""
    if archive.suffix != ".zst":
        with tarfile.open(archive, "r:*") as tar:
            yield tar
        return
    if shutil.which("zstd") is None:
        raise click.ClickException(
            f"Unpacking {archive.name} needs the zstd program. "
            "Install it (brew install zstd, apt install zstd) and fetch again."
        )
    with subprocess.Popen(  # noqa: S603  # nosec B603
        ["zstd", "-dc", "--", str(archive)], stdout=subprocess.PIPE, stderr=subprocess.PIPE
    ) as proc:
        assert proc.stdout is not None and proc.stderr is not None  # both are PIPE
        try:
            with tarfile.open(fileobj=proc.stdout, mode="r|") as tar:
                yield tar
        finally:
            proc.stdout.close()
        if proc.wait() != 0:
            reason = proc.stderr.read().decode(errors="replace")
            raise click.ClickException(f"zstd could not unpack {archive.name}: {reason}")


def _extract(archive: Path, dest: Path, strip: int) -> None:
    """Extract a tar archive into ``dest``: gzip, zstd or uncompressed.

    The whole archive is refused over one absolute or ``..`` name, or one member
    that is not a plain file or directory: the catalog's archives need no links,
    and a link is how a later member gets written somewhere else.
    """
    with _open_tar(archive) as tar:
        for member in tar:
            parts = PurePosixPath(member.name).parts
            if (
                member.name.startswith("/")
                or ".." in parts
                or not (member.isfile() or member.isdir())
            ):
                raise click.ClickException(
                    f"Unsafe archive member {member.name!r}. Nothing was installed."
                )
            if len(parts) > strip:
                member.name = "/".join(parts[strip:])
                tar.extract(member, dest, filter="data")


def _remove(target: Path) -> None:
    # A registered database is a link to the operator's directory: drop the link only.
    if target.is_symlink():
        target.unlink()
    elif target.exists():
        shutil.rmtree(target)


def _install(name: str, entry: jackpot_refdata.Database, root: Path) -> None:
    """Download into a staging directory and rename it into place once all of it verifies.

    A directory the operator named (``dir_env``) may hold other things, such as
    Hostile's cache of other indexes, so files are moved into it one by one.

    ponytail: no resume; an interrupted multi-gigabyte download starts over.
    """
    target = jackpot_refdata.directory(name, root)
    shared = target != root / name
    parent = target if shared else root
    parent.mkdir(parents=True, exist_ok=True)
    mirror = os.environ.get(entry.mirror_env) if entry.mirror_env else None
    with tempfile.TemporaryDirectory(dir=parent, prefix=f".{name}-") as staging:
        content = Path(staging) / "content"
        content.mkdir()
        with httpx.Client(
            follow_redirects=True,
            timeout=60,
            headers={"Accept-Encoding": "identity"},
            event_hooks={"request": [_require_https]},
        ) as client:
            for download in entry.downloads:
                dest = (Path(staging) if download.archive else content) / download.filename
                _download(client, download, dest, mirror)
                if download.archive:
                    unpacked = content / download.dest
                    unpacked.mkdir(parents=True, exist_ok=True)
                    _extract(dest, unpacked, download.strip)
                    dest.unlink()
                    if download.manifest:
                        (unpacked / "manifest.json").write_text(download.manifest)
        missing = [f for f in entry.files if not (content / f).exists()]
        if missing:
            raise click.ClickException(
                f"The download for {name} lacks {', '.join(missing)}. Nothing was installed."
            )
        if shared:
            for item in content.iterdir():
                item.replace(target / item.name)
        else:
            _remove(target)
            content.rename(target)


def _checksum(path: Path, algorithm: str) -> str:
    """Digest of a file, or of a directory as its sorted ``digest  relative/path`` lines."""
    if path.is_dir():
        files = ((f, f.relative_to(path)) for f in path.rglob("*") if f.is_file())
        listing = sorted(
            f"{_checksum(f, algorithm)}  {rel.as_posix()}\n"
            for f, rel in files
            if not any(part.startswith(".") for part in rel.parts)
        )
        return hashlib.new(algorithm, "".join(listing).encode()).hexdigest()
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, algorithm).hexdigest()


def _problems(entry: jackpot_refdata.Database, directory: Path) -> list[str]:
    """How ``directory`` differs from the catalog entry; empty means it matches."""
    problems = []
    for name, checksum in entry.files.items():
        algorithm, _, expected = checksum.partition(":")
        if not (directory / name).exists():
            problems.append(f"{name} is missing")
        elif _checksum(directory / name, algorithm) != expected:
            problems.append(f"{name}: checksum mismatch")
    return problems


@click.group("refdata")
@click.option(
    "--dir",
    "root",
    envvar=jackpot_refdata.DIR_ENV_VAR,
    default=jackpot_refdata.DEFAULT_DIR,
    show_default=True,
    help=f"Reference data directory (env: {jackpot_refdata.DIR_ENV_VAR}).",
)
@click.pass_context
def refdata(ctx: click.Context, root: str) -> None:
    """Manage the reference databases pipelines read."""
    ctx.obj = Path(root).expanduser().resolve()


@refdata.command("list")
@click.pass_obj
def list_databases(root: Path) -> None:
    """Show each database, its download size and whether it is installed."""
    click.echo(f"Reference data directory: {root}")
    for name, entry in jackpot_refdata.CATALOG.items():
        state = "installed" if jackpot_refdata.is_installed(name, root) else "not installed"
        click.echo(f"{name:<22} {_size(entry.size_bytes):>9}  {state:<13}  {entry.title}")


def _check_names(names: tuple[str, ...]) -> None:
    unknown = [n for n in names if n not in jackpot_refdata.CATALOG]
    if unknown:
        raise click.UsageError(
            f"Unknown database: {', '.join(unknown)}. Known: {', '.join(jackpot_refdata.CATALOG)}."
        )


@refdata.command("fetch")
@click.argument("names", nargs=-1, required=True)
@click.option("--force", is_flag=True, help="Download again even if already installed.")
@click.pass_obj
def fetch(root: Path, names: tuple[str, ...], force: bool) -> None:
    """Download, checksum and install databases."""
    _check_names(names)
    for name in names:
        entry = jackpot_refdata.CATALOG[name]
        if not force and jackpot_refdata.is_installed(name, root):
            click.echo(f"{name} is already installed in {jackpot_refdata.directory(name, root)}.")
            continue
        click.echo(f"Fetching {name} ({_size(entry.size_bytes)}) ...")
        try:
            _install(name, entry, root)
        except (httpx.HTTPError, tarfile.TarError, OSError) as exc:
            raise click.ClickException(f"Could not fetch {name}: {exc}") from exc
        click.echo(f"Installed {name} in {jackpot_refdata.directory(name, root)}.")


@refdata.command("verify")
@click.argument("names", nargs=-1)
@click.pass_obj
def verify(root: Path, names: tuple[str, ...]) -> None:
    """Recheck checksums. Without NAMES, every installed database."""
    _check_names(names)
    names = names or tuple(
        n for n in jackpot_refdata.CATALOG if jackpot_refdata.is_installed(n, root)
    )
    if not names:
        click.echo(f"No databases are installed in {root}.")
    failed = False
    for name in names:
        entry = jackpot_refdata.CATALOG[name]
        problems = _problems(entry, jackpot_refdata.directory(name, root))
        click.echo(f"{name}: {'; '.join(problems) if problems else 'OK'}", err=bool(problems))
        failed = failed or bool(problems)
    if failed:
        raise SystemExit(1)


@refdata.command("register")
@click.argument("name")
@click.argument("path", type=click.Path(exists=True, file_okay=False, path_type=Path))
@click.pass_obj
def register(root: Path, name: str, path: Path) -> None:
    """Install a directory you staged yourself. Nothing is downloaded or copied."""
    _check_names((name,))
    if jackpot_refdata.directory(name, root) != root / name:
        dir_env = jackpot_refdata.CATALOG[name].dir_env
        raise click.ClickException(f"{dir_env} is set, so {name} is read from there. Unset it.")
    source = path.resolve()
    problems = _problems(jackpot_refdata.CATALOG[name], source)
    if problems:
        raise click.ClickException(f"Not registered: {'; '.join(problems)} in {source}.")
    target = root / name
    if source != target:  # staged in place already
        if target.exists() and not target.is_symlink():
            raise click.ClickException(f"{target} already holds a copy. Remove it first.")
        root.mkdir(parents=True, exist_ok=True)
        target.unlink(missing_ok=True)
        target.symlink_to(source, target_is_directory=True)
    click.echo(f"Registered {name}: {target} -> {source}")
