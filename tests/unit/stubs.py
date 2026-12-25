"""Stand-ins for the programs the server scripts call. They record their arguments and no more."""

import os
import subprocess


class Stubs:
    """A directory first on PATH, holding stand-in programs; `calls` lists what they were given."""

    def __init__(self, directory):
        self.bin = directory / "bin"
        self.bin.mkdir()
        self.log = directory / "calls"
        self.log.touch()
        self.env = {
            **os.environ,
            "PATH": f"{self.bin}{os.pathsep}{os.environ['PATH']}",
            "STUB_LOG": str(self.log),
        }

    def add(self, name, body="exit 0"):
        stub = self.bin / name
        stub.write_text(f'#!/usr/bin/env bash\necho "{name} $*" >>"$STUB_LOG"\n{body}\n')
        stub.chmod(0o755)

    def run(self, script, *args, interpreter=("bash",), cwd=None, **env):
        return subprocess.run(  # noqa: S603
            [*interpreter, str(script), *args],
            cwd=cwd,
            env={**self.env, **env},
            capture_output=True,
            text=True,
            timeout=60,
        )

    @property
    def calls(self):
        return self.log.read_text().splitlines()
