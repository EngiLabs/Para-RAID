from aiogram import Router, F
from aiogram.types import Message


router = Router(name="spidor_admin_stuff")


@router.message(F.video, F.from_user.id == 350531376)
async def video_id(message: Message):
    await message.answer(f"video: <code>{message.video.file_id}</code>")


@router.message(F.photo, F.from_user.id == 350531376)
async def photo_id(message: Message):
    await message.answer(f"photo: <code>{message.photo[-1].file_id}</code>")


@router.message(F.document, F.from_user.id == 350531376)
async def best_file_hosting_ever(message: Message):
    await message.answer(f"document: <code>{message.document.file_id}</code>")


@router.message(F.sticker, F.from_user.id == 350531376)
async def sticker_id(message: Message):
    await message.answer(f"sticker: <code>{message.sticker.file_id}</code>")


@router.message(F.animation, F.from_user.id == 350531376)
async def animation_id(message: Message):
    await message.answer(f"animation: <code>{message.animation.file_id}</code>")
