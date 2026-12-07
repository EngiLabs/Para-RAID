from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton, ReplyKeyboardRemove

INLINE_MOVEMENT = InlineKeyboardMarkup(inline_keyboard=[
    [
        InlineKeyboardButton(text="⬆️", callback_data="move_forward")
    ],
    [
        InlineKeyboardButton(text="⬅️", callback_data="move_left"),
        InlineKeyboardButton(text="⏹️", callback_data="move_stop"),
        InlineKeyboardButton(text="➡️", callback_data="move_right"),
    ],
    [
        InlineKeyboardButton(text="⬇️", callback_data="move_backward")
    ],
])


INLINE_EMOTES = InlineKeyboardMarkup(inline_keyboard=[
    [
        InlineKeyboardButton(text="tripod RF",  callback_data="pose_tripod_rf"),
        InlineKeyboardButton(text="default",    callback_data="pose_home"),
    ],
    [
        InlineKeyboardButton(text="hiii",       callback_data="emote_greeting"),
        InlineKeyboardButton(text="eugen.wave", callback_data="emote_wave"),
    ],
    [
        InlineKeyboardButton(text="fortnite",   callback_data="emote_fortnite"),
        InlineKeyboardButton(text="star",       callback_data="emote_star"),
    ]
])


INLINE_MAIN = InlineKeyboardMarkup(inline_keyboard=[
    [
        InlineKeyboardButton(text="🎮 Control",   callback_data="show_control"),
        InlineKeyboardButton(text="🎭 Emotes",    callback_data="show_emotes"),
    ],
    [
        InlineKeyboardButton(text="🖥️ Status",    callback_data="req_status"),
        InlineKeyboardButton(text="📊 Telemetry", callback_data="req_telemetry"),
    ],
    [
        InlineKeyboardButton(text="📷 Photo",     callback_data="req_photo"),
    ]
])


REPLY_RESET = ReplyKeyboardRemove()
