from __future__ import annotations

from base64 import b64decode

from aiogram import F, Router
from aiogram.types import BufferedInputFile, Message

import config as global_config
from ..api_client import raid_api
from ..botconfig.data import FILTERED

router = Router(name="spidor_NLU")


@router.message(F.text & ~F.text.startswith("/"))
async def handle_free_text(message: Message) -> None:
    if global_config.ALLOWED_USERS and message.from_user and message.from_user.id not in global_config.ALLOWED_USERS:
        return

    text = (message.text or "").strip()
    if not text:
        return


    ack = await raid_api.send_text(text, execute=True, wait_execution=False)
    if ack is None:
        await message.answer("Para-RAID server is unreachable or unit is offline")
        return

    status = ack.get("status")
    if status == "filtered":
        await message.answer_sticker(FILTERED)
        return

    if status != "ok":
        await message.answer(f"NLU error: {ack.get('detail', 'unknown error')}")
        return

    calls = ack.get("tool_calls") or []
    summary = "\n".join(c.get("name", "?") for c in calls) or "done"
    await message.answer(f"OK:\n<code>{summary}</code>\n({ack.get('latency_ms', 0):.0f} ms)")


    res = ack if "execution" in ack else await raid_api.wait_text_execution(str(ack.get("req_id", "")))
    if res is None:
        await message.answer("lost connection while waiting for chain execution")
        return
    if res.get("status") not in ("ok", None):
        await message.answer(f"execution error: {res.get('detail', 'unknown error')}")
        return

    for idx, step in enumerate(res.get("execution") or [], start=1):
        act = step.get("action")
        step_status = step.get("status")

        if act == "photo":
            if step_status == "ok" and step.get("image"):
                img_bytes = b64decode(step["image"])
                await message.answer_photo(
                    BufferedInputFile(img_bytes, filename=f"spidor_step{idx}.jpg")
                )
            else:
                await message.answer(f"photo error (step {idx}): {step.get('detail', 'no frame')}")

        elif act == "telemetry":
            if step.get("formatted"):
                await message.answer(f"<pre>{step['formatted']}</pre>")
            else:
                await message.answer(f"telemetry (step {idx}): {step.get('telemetry') or 'no data'}")

        elif act == "status":
            if step.get("formatted"):
                await message.answer(f"<pre>{step['formatted']}</pre>")
            else:
                await message.answer(
                    f"gait: {step.get('gait')} | speed: {step.get('speed_mms')} mm/s"
                )
