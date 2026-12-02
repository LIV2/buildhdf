import os
from pathlib import Path

import pytest

from buildhdf.answers import Answers
from buildhdf.interp import Interpreter
from buildhdf.parser import parse

ADF_DIR = Path(os.environ.get("BUILDHDF_ADF_DIR", Path(__file__).resolve().parent.parent / "media" / "adf"))


def run_script(src, answers=None, **kw):
    """Run script text; return (interpreter, result)."""
    if isinstance(answers, dict):
        answers = Answers.from_dict(answers)
    it = Interpreter(parse(src), answers=answers, **kw)
    return it, it.run()


def ev(src, **kw):
    """Evaluate script text and return the value of its last statement."""
    it = Interpreter(parse(src), **kw)
    return it.run_block(it.nodes)


def read_adf_file(adf: Path, ami_path: str) -> bytes:
    from amitools.fs.ADFSVolume import ADFSVolume
    from amitools.fs.blkdev.BlkDevFactory import BlkDevFactory
    from amitools.fs.FSString import FSString

    blkdev = BlkDevFactory().open(str(adf), read_only=True)
    vol = ADFSVolume(blkdev)
    vol.open()
    try:
        return vol.get_path_name(FSString(ami_path)).get_file_data()
    finally:
        vol.close()
        blkdev.close()


@pytest.fixture(scope="session")
def os31_install_script() -> bytes:
    adf = ADF_DIR / "amiga-os-310-install.adf"
    if not adf.exists():
        pytest.skip(f"{adf} not found (set BUILDHDF_ADF_DIR)")
    return read_adf_file(adf, "Install/Install")
