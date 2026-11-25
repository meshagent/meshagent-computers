import os
import subprocess

import pytest

from meshagent.computers import docker as docker_module
from meshagent.computers.docker import DockerComputer, _async_check_output


@pytest.mark.asyncio
async def test_async_check_output_shell_and_exec_preserve_failure_fields():
    assert await _async_check_output("printf stdout", shell=True) == b"stdout"
    assert await _async_check_output("printf", "stdout") == b"stdout"

    with pytest.raises(subprocess.CalledProcessError) as exc_info:
        await _async_check_output(
            "printf stdout; printf stderr >&2; exit 7",
            shell=True,
        )

    exc = exc_info.value
    assert exc.returncode == 7
    assert exc.cmd == ("printf stdout; printf stderr >&2; exit 7",)
    assert exc.output == b"stdout"
    assert exc.stderr == b"stderr"

    with pytest.raises(subprocess.CalledProcessError) as exec_exc_info:
        await _async_check_output(
            "sh",
            "-c",
            "printf stdout; printf stderr >&2; exit 7",
        )

    exec_exc = exec_exc_info.value
    assert exec_exc.returncode == 7
    assert exec_exc.cmd == ("sh", "-c", "printf stdout; printf stderr >&2; exit 7")
    assert exec_exc.output == b"stdout"
    assert exec_exc.stderr == b"stderr"


@pytest.mark.asyncio
async def test_docker_computer_aenter_awaits_exec_before_stripping_geometry(
    monkeypatch,
):
    class Result:
        stdout = "container-id\n"

    run_calls = []

    def fake_run(*args, **kwargs):
        run_calls.append((args, kwargs))
        return Result()

    async def fake_exec(self, cmd):
        exec_calls.append(cmd)
        return "1600 900\n"

    exec_calls = []
    monkeypatch.setattr(docker_module.subprocess, "run", fake_run)
    monkeypatch.setattr(DockerComputer, "_exec", fake_exec)

    computer = DockerComputer()
    result = await computer.__aenter__(context=object())

    assert result is computer
    assert computer.dimensions == (1600, 900)
    assert run_calls == [
        (
            (
                [
                    "docker",
                    "ps",
                    "-q",
                    "-f",
                    "name=cua-sample-app",
                ],
            ),
            {"capture_output": True, "text": True},
        )
    ]
    assert exec_calls == ["DISPLAY=:99 xdotool getdisplaygeometry"]


@pytest.mark.asyncio
async def test_docker_computer_commands_match_python_source(monkeypatch) -> None:
    calls: list[tuple[tuple, dict]] = []

    async def fake_check_output(*args, **kwargs):
        calls.append((args, kwargs))
        return b"ok"

    monkeypatch.setattr(docker_module, "_async_check_output", fake_check_output)
    computer = DockerComputer()

    assert await computer._exec('echo "hi"') == "ok"
    assert calls.pop(0) == (
        ("docker", "exec", "cua-sample-app", "sh", "-c", 'echo "hi"'),
        {},
    )

    assert await computer.screenshot(context=object()) == "ok"
    assert calls.pop(0) == (
        (
            "docker",
            "exec",
            "cua-sample-app",
            "sh",
            "-c",
            "export DISPLAY=:99 && import -window root png:- | base64 -w 0",
        ),
        {},
    )

    await computer.click(context=object(), x=10, y=20, button="middle")
    await computer.click(context=object(), x=10, y=20, button="unknown")
    await computer.double_click(context=object(), x=3, y=4)
    await computer.scroll(context=object(), x=1, y=2, scroll_x=99, scroll_y=-2)
    await computer.type(context=object(), text="don't")
    await computer.move(context=object(), x=5, y=6)
    await computer.keypress(context=object(), keys=["ENTER", "SPACE", "x"])
    await computer.drag(context=object(), path=[])
    await computer.drag(context=object(), path=[{"x": 1, "y": 2}, {"x": 3, "y": 4}])

    commands = [
        "DISPLAY=:99 xdotool mousemove 10 20 click 2",
        "DISPLAY=:99 xdotool mousemove 10 20 click 1",
        "DISPLAY=:99 xdotool mousemove 3 4 click --repeat 2 1",
        "DISPLAY=:99 xdotool mousemove 1 2",
        "DISPLAY=:99 xdotool click 4",
        "DISPLAY=:99 xdotool click 4",
        "DISPLAY=:99 xdotool type -- 'don'\\''t'",
        "DISPLAY=:99 xdotool mousemove 5 6",
        "DISPLAY=:99 xdotool key Return+space+x",
        "DISPLAY=:99 xdotool mousemove 1 2 mousedown 1",
        "DISPLAY=:99 xdotool mousemove 3 4",
        "DISPLAY=:99 xdotool mouseup 1",
    ]
    assert calls == [
        (("docker", "exec", "cua-sample-app", "sh", "-c", command), {})
        for command in commands
    ]


@pytest.mark.asyncio
async def test_docker_computer_unsupported_url_methods_raise_runtime_error() -> None:
    computer = DockerComputer()

    with pytest.raises(
        RuntimeError, match="get_current_url is not supported by DockerComputer"
    ):
        await computer.get_current_url(context=object())
    with pytest.raises(RuntimeError, match="goto is not supported by DockerComputer"):
        await computer.goto(context=object(), url="https://example.test")
    with pytest.raises(RuntimeError, match="back is not supported by DockerComputer"):
        await computer.back(context=object())
    with pytest.raises(
        RuntimeError, match="forward is not supported by DockerComputer"
    ):
        await computer.forward(context=object())


@pytest.mark.asyncio
async def test_docker_exec_keeps_shell_syntax_inside_container(tmp_path, monkeypatch):
    docker = tmp_path / "docker"
    arguments = tmp_path / "arguments"
    marker = tmp_path / "host-executed"
    docker.write_text(
        '#!/bin/sh\nprintf \'%s\\0\' "$@" > "$MESHAGENT_DOCKER_ARGS"\nprintf ok\n'
    )
    docker.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path) + os.pathsep + os.environ["PATH"])
    monkeypatch.setenv("MESHAGENT_DOCKER_ARGS", str(arguments))
    attack = f"$(touch {marker}) `touch {marker}` $HOME ' \" \\\n"

    async def check(computer, command):
        assert await computer._exec(command) == "ok"
        assert not marker.exists(), "container command executed on the host"
        assert arguments.read_bytes().split(b"\0")[:-1] == [
            b"exec",
            computer.container_name.encode(),
            b"sh",
            b"-c",
            command.encode(),
        ]

    computer = DockerComputer()
    await check(computer, "echo ordinary")
    await check(computer, attack)
    await computer.type(context=object(), text=attack)
    assert not marker.exists()
    assert arguments.read_bytes().split(b"\0")[-2].decode() == (
        "DISPLAY=:99 xdotool type -- '" + attack.replace("'", "'\\''") + "'"
    )
    await computer.keypress(context=object(), keys=[attack])
    assert not marker.exists()
    assert (
        arguments.read_bytes().split(b"\0")[-2].decode()
        == "DISPLAY=:99 xdotool key " + attack
    )
    await check(DockerComputer(container_name=attack), "echo ordinary")
    computer = DockerComputer(display=attack)
    await computer.screenshot(context=object())
    assert not marker.exists()
    assert arguments.read_bytes().split(b"\0")[-2].decode() == (
        f"export DISPLAY={attack} && import -window root png:- | base64 -w 0"
    )
