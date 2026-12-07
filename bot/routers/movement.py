# REUNION MOVEMENT

from aiogram import Router, F
from aiogram.filters import Command
from aiogram.types import CallbackQuery, Message

from ..api_client import raid_api
from ..botconfig.keyboards import INLINE_MOVEMENT, INLINE_EMOTES


router = Router(name="spidor_movement")

DIRECTION_MAP = {
    "move_forward": "forward",
    "move_backward": "backward",
    "move_left": "left",
    "move_right": "right"
}


@router.callback_query(F.data == "show_control")
async def show_control(callback: CallbackQuery):
    await callback.message.edit_text(
        "Movement Control",
        reply_markup=INLINE_MOVEMENT
    )
    await callback.answer()


@router.callback_query(F.data.in_(DIRECTION_MAP))
async def handle_movement(callback: CallbackQuery):
    if not await raid_api.move(DIRECTION_MAP[callback.data], distance_m=.1):
        await callback.message.answer("an error occured during movement call")
    await callback.answer()


@router.callback_query(F.data == "move_stop")
async def handle_stop(callback: CallbackQuery):
    if not await raid_api.stop():
        await callback.message.answer("an error occured during stop call")
    await callback.answer()


EMOTE_CALLBACK_MAP = {
    "emote_greeting": "greeting",
    "emote_wave": "wave",
    "emote_fortnite": "fortnite",
}


@router.callback_query(F.data == "show_emotes")
async def show_emotes(callback: CallbackQuery):
    await callback.message.edit_text(
        "choose emote:",
        reply_markup=INLINE_EMOTES,
    )
    await callback.answer()


@router.callback_query(F.data.in_(EMOTE_CALLBACK_MAP))
async def handle_emote_callback(callback: CallbackQuery):
    emote_name = EMOTE_CALLBACK_MAP[callback.data]
    await callback.answer()
    await callback.message.answer("proceeding...")
    if not await raid_api.emote(emote_name):
        await callback.message.answer(f"got an error while proceeding '{emote_name}'")


@router.message(Command("emote"))
async def handle_emote_command(message: Message):
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) < 2 or not parts[1].strip():
        await message.answer("choose emote:", reply_markup=INLINE_EMOTES)
    else:
        emote_name = parts[1].strip()
        if emote_name not in EMOTE_CALLBACK_MAP.keys():
            await message.answer("there's no such emote bro")
        else:
            await message.answer("proceeding...")
            if not await raid_api.emote(emote_name):
                await message.answer(f"got an error while proceeding '{emote_name}'")
