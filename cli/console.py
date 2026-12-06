from __future__ import annotations

import asyncio
from datetime import datetime
import os
from typing import Any

from httpx import AsyncClient, ConnectError
from prompt_toolkit import PromptSession
from prompt_toolkit.auto_suggest import AutoSuggestFromHistory
from prompt_toolkit.formatted_text import HTML
from prompt_toolkit.history import InMemoryHistory
from prompt_toolkit.styles import Style
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

import config as global_config
from cli.completer import create_cli_completer
from cli.parser import parse_command

import logging
logging.getLogger('httpx').disabled = True


console = Console()

CLI_STYLE = Style.from_dict({
    "prompt": "ansicyan bold",
    "bottom-toolbar": "bg:#222222 #ffffff",
    "bottom-toolbar.on": "#00ff00 bold",
    "bottom-toolbar.off": "#ff4444 bold",
    "bottom-toolbar.info": "#00d7ff",
})


class CLI:
    def __init__(self, host: str, port: int):
        connect_host = "127.0.0.1" if host in ("0.0.0.0", "", None) else host
        self.base_url = f"http://{connect_host}:{port}"
        self.client = AsyncClient(base_url=self.base_url, timeout=5.0)
        self.current_speed_mms: float = global_config.DEFAULT_SPEED_MMS
        self.latest_status: dict[str, Any] = {}
        self.server_online = False
        self._running = False
        self._bg_task: asyncio.Task | None = None

    async def start(self) -> None:
        self._running = True
        self._bg_task = asyncio.create_task(self._poll_status_loop())

    async def close(self) -> None:
        self._running = False
        if self._bg_task:
            self._bg_task.cancel()
        await self.client.aclose()

    async def _poll_status_loop(self) -> None:
        while self._running:
            try:
                resp = await self.client.get("/api/status")
                if resp.status_code == 200:
                    self.latest_status = resp.json()
                    if "current_speed_mms" in self.latest_status:
                        self.current_speed_mms = float(self.latest_status["current_speed_mms"])
                    self.server_online = True
                else:
                    self.server_online = False
            except:
                self.server_online = False
            await asyncio.sleep(5.)

    def get_bottom_toolbar(self) -> HTML:
        if not self.server_online:
            return HTML(
                ' <style class="bottom-toolbar.off">SERVER IS OFFLINE</style>'
                f' | URL: {self.base_url} '
            )

        connected = self.latest_status.get("connected", False)
        telem = self.latest_status.get("telemetry", {})
        pos = self.latest_status.get("position", {})
        gait = self.latest_status.get("current_gait", "unknown")

        unit_badge = (
            '<style class="bottom-toolbar.on">UNIT ONLINE</style>'
            if connected else
            '<style class="bottom-toolbar.off">UNIT OFFLINE</style>'
        )

        x = pos.get("x", 0.0)
        y = pos.get("y", 0.0)

        return HTML(
            f' {unit_badge}'
            f' | gait: <style class="bottom-toolbar.info">{gait}</style>'
            f' | position: ({x:.2f}, {y:.2f})'
            f' | speed: {self.current_speed_mms:g} mm/s '
        )

    async def send_command(self, payload: dict[str, Any]) -> dict[str, Any]:
        resp = await self.client.post("/api/command", json=payload)
        resp.raise_for_status()
        return resp.json()

    async def send_text(self, text: str, wait_execution: bool = False) -> dict[str, Any]:
        resp = await self.client.post(
            "/api/text",
            json={"text": text, "execute": True, "wait_execution": wait_execution},
            timeout=180,
        )
        resp.raise_for_status()
        return resp.json()

    async def wait_text_execution(self, req_id: str) -> dict[str, Any]:
        resp = await self.client.get(f"/api/text/{req_id}", timeout=180)
        resp.raise_for_status()
        return resp.json()

    async def stop_robot(self) -> None:
        try:
            await self.send_command({"action": "estop", "immediate": True})
            console.print("[bold red]emergency stop has been casted[/bold red]")
        except Exception as e:
            console.print(f"[bold red]: {e}[/bold red]")

    async def capture_photo(self, save_path: str | None = None) -> None:
        try:
            await self.send_command({"action": "photo"})
            console.print("[cyan]request sent, awaiting response...[/cyan]")
            await asyncio.sleep(1.0)

            resp = await self.client.get("/api/photo")
            if resp.status_code == 200:
                if not save_path:
                    os.makedirs("captures", exist_ok=True)
                    filename = f"photo_{datetime.now().strftime('%Y%m%d_%H%M%S')}.jpg"
                    save_path = os.path.join("captures", filename)

                with open(save_path, "wb") as f:
                    f.write(resp.content)
                console.print(f"[bold green][OK] successfully saved:[/bold green] [underline]{save_path}[/underline]")
            elif resp.status_code == 404:
                console.print("[yellow]there's no gathered shot, try again in a second[/yellow]")
            else:
                console.print(f"[red]photo gathering error: HTTP {resp.status_code}[/red]")
        except Exception as e:
            console.print(f"[bold red]photo error: {e}[/bold red]")

    @staticmethod
    def print_help() -> None:
        table = Table(title="available CLI commands:", border_style="cyan")
        table.add_column("cmd", style="bold green")
        table.add_column("xmpl", style="yellow")
        table.add_column("dscr", style="white")

        table.add_row(
            "twist",
            "twist 0 80 / twist 0 80 0 2s / twist 0 0 500 1500ms",
            "set velocity: <vx_mms> <vz_mms> [omega_mrad_s] [duration_s|ms]",
        )
        table.add_row(
            "goto_delta",
            "goto_delta 0 200 / goto_delta 0 200 1570 80",
            "relative move: <dx_mm> <dz_mm> [dpsi_mrad] [max_v_mms]",
        )
        table.add_row(
            "stop / halt / x",
            "",
            "gracefully stop movement",
        )
        table.add_row(
            "estop / Ctrl+C",
            "",
            "immediately stop all movement",
        )
        table.add_row(
            "gait",
            "gait push / gait trot / gait creep",
            "switch the gait",
        )
        table.add_row(
            "body_pose",
            "body_pose 0 0 0 0 0.1 0",
            "body offset & tilt: <dx> <dy> <dz> (mm) <roll> <pitch> <yaw> (rad)",
        )
        table.add_row(
            "leg_vectors",
            "leg_vectors 15 0 0 0 0 ... (12 vals)",
            "direct leg control: <mask 0..15> <mode 0=mm|1=mm/s> + 4×(x y z)",
        )
        table.add_row(
            "pose",
            "pose 0 0 0 ... (12 angles)",
            "set 12 joint angles in deg: RF, LF, RB, LB × (phi, alpha, beta)",
        )
        table.add_row(
            "home",
            "",
            "return servos to default home position",
        )
        table.add_row(
            "relax",
            "",
            "relax (detach) all servos",
        )
        table.add_row(
            "wake",
            "",
            "re-attach and hold servos (!relax)",
        )
        table.add_row(
            "reset_odom",
            "",
            "reset odometry and server position to (0, 0, 0)",
        )
        table.add_row(
            "speed",
            "speed 80",
            f"set linear speed in mm/s for NLU / goto navigation (1-{int(global_config.MAX_LINEAR_SPEED_MMS)})",
        )
        table.add_row(
            "goto / nav",
            "goto 1.5 2.0",
            "navigate to map coordinates {X, Y} in meters",
        )
        table.add_row(
            "say / nlu / text",
            "say иди вперёд 1 метр и сделай фото",
            "send Russian natural-language command to NLU",
        )
        table.add_row(
            "photo",
            "photo / photo my_shot.jpg",
            "request a photo from camera and save it",
        )
        table.add_row(
            "video",
            "",
            "start WebRTC video stream from unit",
        )
        table.add_row(
            "status / telemetry",
            "",
            "show unit status and latest telemetry",
        )
        table.add_row(
            "help / ?",
            "",
            "show this page",
        )
        table.add_row(
            "exit / quit / Ctrl+D",
            "",
            "exit CLI",
        )

        console.print(table)

    def print_status_details(self) -> None:
        if not self.server_online:
            console.print("[bold red]server is unreachable[/bold red]")
            return

        table = Table(title="unit telemetry", border_style="blue")
        table.add_column("key", style="cyan")
        table.add_column("value", style="bold white")

        connected = self.latest_status.get("connected", False)
        table.add_row("connection", "W" if connected else "L")

        age_s = self.latest_status.get("telemetry_age_s")
        table.add_row("telemetry age", f"{age_s:.1f}s ago" if age_s is not None else "no data yet")

        telem = self.latest_status.get("telemetry", {})
        table.add_row("IR", str(telem.get("ir_sensors", [])))
        table.add_row(
            "IMU",
            f"R={telem.get('imu_roll', 0.0):.1f}° P={telem.get('imu_pitch', 0.0):.1f}° Y={telem.get('imu_yaw', 0.0):.1f}°",
        )
        table.add_row("IMU accel/gyro", f"{telem.get('imu_accel', [])} / {telem.get('imu_gyro', [])}")
        table.add_row("odom delta", str(telem.get("odom_delta", {})))
        table.add_row("status flags", f"0x{int(telem.get('status_flags', 0)):02X}")
        table.add_row("GAIT", str(self.latest_status.get("current_gait", "-")))
        table.add_row("speed", f"{self.latest_status.get('current_speed_mms', self.current_speed_mms):g} mm/s")
        table.add_row("nav active", "yes" if self.latest_status.get("nav_active") else "no")

        pos = self.latest_status.get("position", {})
        table.add_row("(X, Y)", f"({pos.get('x', 0.0):.2f}, {pos.get('y', 0.0):.2f})")
        table.add_row("heading", f"{pos.get('heading', 0.0):.1f}°")
        table.add_row("has_frame flag", "ye" if self.latest_status.get("has_frame") else "nah")

        console.print(table)


async def run_cli() -> None:
    host = global_config.SERVER_HOST
    port = global_config.SERVER_PORT

    cli = CLI(host, port)
    await cli.start()

    console.print(Panel.fit(
        r"""[bold cyan]
 ____                       ____      _    ___ ____  
|  _ \ __ _ _ __ __ _      |  _ \    / \  |_ _|  _ \ 
| |_) / _` | '__/ _` |_____| |_) |  / _ \  | || | | |
|  __/ (_| | | | (_| |_____|  _ <  / ___ \ | || |_| |
|_|   \__,_|_|  \__,_|     |_| \_\/_/   \_\___|____/ 
[/bold cyan]
[bold white]PARA-Raid CLI[/bold white]
[dim]server is at [underline]""" + cli.base_url + r"""[/underline][/dim]
[dim][bold]help[/bold] = available commands[/dim]
""",
        border_style="cyan"
    ))

    session = PromptSession(
        history=InMemoryHistory(),
        auto_suggest=AutoSuggestFromHistory(),
        completer=create_cli_completer(),
        style=CLI_STYLE,
    )

    try:
        while True:
            try:
                user_input = await session.prompt_async(
                    HTML("<prompt>&gt;&gt;&gt; </prompt>"),
                    bottom_toolbar=cli.get_bottom_toolbar,
                )
            except KeyboardInterrupt:  # Ctrl+C
                await cli.stop_robot()
                continue
            except EOFError:  # Ctrl+D
                break

            user_input = user_input.strip()
            if not user_input:
                continue

            try:
                cmd_data = parse_command(user_input, current_speed_mms=cli.current_speed_mms)
                if not cmd_data:
                    continue

                action = cmd_data.get("action")

                if action == "exit":
                    break
                elif action == "help":
                    cli.print_help()
                elif action == "status":
                    cli.print_status_details()
                elif action == "set_speed":
                    cli.current_speed_mms = cmd_data["speed_mms"]
                    res = await cli.send_command(cmd_data)
                    console.print(f"[green]speed set to {cli.current_speed_mms:g} mm/s (server: {res.get('status')})[/green]")
                elif action == "text":
                    ack = await cli.send_text(cmd_data["text"], wait_execution=False)
                    status = ack.get("status")
                    if status == "filtered":
                        console.print(f"[yellow][FILTERED][/yellow] ({ack.get('latency_ms', 0):.1f} ms)")
                    elif status == "ok":
                        calls = ack.get("tool_calls") or []
                        summary = ", ".join(f"{c.get('name')}({c.get('arguments')})" for c in calls)
                        console.print(f"[bold green][NLU {ack.get('source')}][/bold green] {summary} ({ack.get('latency_ms', 0):.1f} ms)")
                        res = ack if "execution" in ack else await cli.wait_text_execution(str(ack.get("req_id", "")))
                        for idx, step in enumerate(res.get("execution") or [], start=1):
                            act = step.get("action")
                            if act == "photo" and step.get("image"):
                                from base64 import b64decode

                                os.makedirs("captures", exist_ok=True)
                                filename = f"photo_{datetime.now().strftime('%Y%m%d_%H%M%S')}_step{idx}.jpg"
                                save_path = os.path.join("captures", filename)
                                with open(save_path, "wb") as f:
                                    f.write(b64decode(step["image"]))
                                console.print(f"[bold green][OK] step {idx} photo saved:[/bold green] [underline]{save_path}[/underline]")
                            elif act in ("telemetry", "status") and step.get("formatted"):
                                console.print(f"[cyan]--- step {idx} ({act}) ---[/cyan]\n{step['formatted']}")
                    else:
                        console.print(f"[red][NLU error][/red] {ack}")
                elif action == "photo":
                    await cli.capture_photo(cmd_data.get("save_path"))
                else:
                    res = await cli.send_command(cmd_data)
                    if res.get("status") == "ok":
                        if action == "twist":
                            vx = res.get("vx_mms", 0.0)
                            vz = res.get("vz_mms", 0.0)
                            omega = res.get("omega_mrad_s", 0.0)
                            if res.get("timed"):
                                dur = res.get("duration_s")
                                console.print(
                                    f"[bold green]> twist (vx={vx}, vz={vz} mm/s, omega={omega} mrad/s) "
                                    f"started (duration: {dur}s)...[/bold green]"
                                )
                            else:
                                console.print(
                                    f"[bold green]> twist (vx={vx}, vz={vz} mm/s, omega={omega} mrad/s) "
                                    f"started (continuous)[/bold green]"
                                )
                        else:
                            console.print(f"[green][OK]: {action}[/green]")
                    else:
                        console.print(f"[yellow][result]: {res}[/yellow]")

            except ValueError as ve:
                console.print(f"[bold red]input error:[/bold red] {ve}")
            except ConnectError:
                console.print(f"[bold red]connection error:[/bold red] can't connect to the server ({cli.base_url})")
            except Exception as e:
                console.print(f"[bold red]execution error:[/bold red] {e}")

    finally:
        await cli.close()
        console.print("[dim]CLI execution finished[/dim]")


if __name__ == "__main__":
    asyncio.run(run_cli())
