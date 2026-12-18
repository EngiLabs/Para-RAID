from __future__ import annotations

from dataclasses import dataclass

# 12 servo angles in degrees: RF, LF, RB, LB x (phi, alpha, beta)
# Neutral stance for HOME_R = 75 mm, HOME_Y = -70 mm
NEUTRAL_POSE: list[float] = [
    0.0, -2.37, 104.18,   # RF
    0.0, -2.37, 104.18,   # LF
    0.0, -2.37, 104.18,   # RB
    0.0, -2.37, 104.18,   # LB
]

# Tripod-ready stance: CoM shifted (-22, -22) mm into LF-RB-LB triangle (+31.0 mm margin)
# so RF can be lifted / non-supporting while LF, RB, LB stay planted.
TRIPOD_RF_POSE: list[float] = [
    0.0, -0.73, 80.13,    # RF (unloaded / ready to lift)
    22.53, -1.12, 100.24, # LF
    22.53, -1.12, 100.24, # RB
    0.0, -16.09, 117.62,  # LB
]

POSE_PRESETS: dict[str, list[float]] = {
    "neutral":      list(NEUTRAL_POSE),
    "home":         list(NEUTRAL_POSE),
    "crouch":       [0.0,  14.66, 119.33,    0.0,  14.66, 119.33,    0.0,  14.66, 119.33,    0.0,  14.66, 119.33],
    "tall":         [0.0, -18.29,  85.32,    0.0, -18.29,  85.32,    0.0, -18.29,  85.32,    0.0, -18.29,  85.32],
    "tilt_forward": [0.0,  10.21, 115.86,    0.0,  10.21, 115.86,    0.0, -14.32,  90.44,    0.0, -14.32,  90.44],
    "tilt_back":    [0.0, -14.32,  90.44,    0.0, -14.32,  90.44,    0.0,  10.21, 115.86,    0.0,  10.21, 115.86],
    "tripod_rf":    list(TRIPOD_RF_POSE),
}


@dataclass(frozen=True)
class EmoteFrame:
    angles: list[float]
    delay_s: float
    stance: tuple[int, ...] = (0, 1, 2, 3)


DEFAULT_INTERP_STEP_S: float = 0.05


def _smoothstep01(u: float) -> float:
    u = max(0.0, min(1.0, u))
    return u * u * (3.0 - 2.0 * u)


def interpolate_emote_frames(
    keyframes: list[EmoteFrame],
    start_angles: list[float] | None = None,
    step_s: float = DEFAULT_INTERP_STEP_S,
    smooth_ease: bool = False,
) -> list[EmoteFrame]:
    if not keyframes:
        return []

    dense: list[EmoteFrame] = []
    prev_angles = list(start_angles) if start_angles is not None else list(keyframes[0].angles)
    prev_stance = set(keyframes[0].stance) if start_angles is None else {0, 1, 2, 3}

    for frame in keyframes:
        if all(abs(a - b) < 1e-4 for a, b in zip(prev_angles, frame.angles)):
            dense.append(EmoteFrame(list(frame.angles), frame.delay_s, frame.stance))
            prev_angles = list(frame.angles)
            prev_stance = set(frame.stance)
            continue

        n = max(1, int(round(frame.delay_s / max(step_s, 0.005))))
        sub_delay = frame.delay_s / n
        mid_stance = tuple(i for i in range(4) if i in prev_stance and i in frame.stance)
        for step in range(1, n + 1):
            u = step / n
            s = _smoothstep01(u) if smooth_ease else u
            interp = [
                round(a + (b - a) * s, 2)
                for a, b in zip(prev_angles, frame.angles)
            ]
            sub_stance = frame.stance if step == n else mid_stance
            dense.append(EmoteFrame(interp, sub_delay, sub_stance))
        prev_angles = list(frame.angles)
        prev_stance = set(frame.stance)

    return dense


EMOTE_ALIASES: dict[str, str] = {
    "greeting": "greeting",
    "приветствие": "greeting",
    "привет": "greeting",
    "hi": "greeting",
    "hello": "greeting",
    "wave": "wave",
    "волна": "wave",
    "волна рукой": "wave",
    "помахать": "wave",
    "fortnite": "fortnite",
    "фортнайт": "fortnite",
    "танец": "fortnite",
    "танец из фортнайта": "fortnite",
    "dance": "fortnite",
    "star": "star",
    "звезда": "star",
    "звёздочка": "star",
    "пятиконечная звезда": "star",
    "easter": "easter",
    "пасхалка": "easter",
    "salute": "easter",
}

EMOTE_LABELS: dict[str, str] = {
    "greeting": "Приветствие",
    "wave": "Волна рукой",
    "fortnite": "Танец из Фортнайта",
    "star": "Звезда",
    "easter": "Пасхалка",
}

EMOTE_KEYFRAMES: dict[str, list[EmoteFrame]] = {
    "greeting": [
        # Friendly bow on all 4 feet
        EmoteFrame([-4.66, 19.42, 127.26, -4.66, 19.42, 127.26, -4.01, -13.42, 86.65, -4.01, -13.42, 86.65], 0.32, (0, 1, 2, 3)),
        # Shift CoM into LF-RB-LB support triangle before lifting RF
        EmoteFrame([0.0, -0.73, 80.13, 22.53, -1.12, 100.24, 22.53, -1.12, 100.24, 0.0, -16.09, 117.62], 0.28, (0, 1, 2, 3)),
        # Lift RF and hold phi/alpha steady while waving tibia (beta) like a human hand
        EmoteFrame([12.0, 44.0, 35.0, 22.53, -1.12, 100.24, 22.53, -1.12, 100.24, 0.0, -16.09, 117.62], 0.32, (1, 2, 3)),
        EmoteFrame([12.0, 44.0, 92.0, 22.53, -1.12, 100.24, 22.53, -1.12, 100.24, 0.0, -16.09, 117.62], 0.26, (1, 2, 3)),
        EmoteFrame([12.0, 44.0, 35.0, 22.53, -1.12, 100.24, 22.53, -1.12, 100.24, 0.0, -16.09, 117.62], 0.26, (1, 2, 3)),
        EmoteFrame([12.0, 44.0, 92.0, 22.53, -1.12, 100.24, 22.53, -1.12, 100.24, 0.0, -16.09, 117.62], 0.26, (1, 2, 3)),
        EmoteFrame([12.0, 44.0, 40.0, 22.53, -1.12, 100.24, 22.53, -1.12, 100.24, 0.0, -16.09, 117.62], 0.26, (1, 2, 3)),
        # Plant RF back down, then return to neutral
        EmoteFrame([0.0, -0.73, 80.13, 22.53, -1.12, 100.24, 22.53, -1.12, 100.24, 0.0, -16.09, 117.62], 0.28, (0, 1, 2, 3)),
        EmoteFrame(NEUTRAL_POSE, 0.28, (0, 1, 2, 3)),
    ],
    "wave": [
        # Shift CoM safely into LF-RB-LB triangle
        EmoteFrame([0.0, -0.73, 80.13, 22.53, -1.12, 100.24, 22.53, -1.12, 100.24, 0.0, -16.09, 117.62], 0.28, (0, 1, 2, 3)),
        # Phase-shifted travelling wave across all 3 servos (phi -> alpha -> beta, 90 deg lag, 2 cycles)
        EmoteFrame([0.0, 19.0, 62.0, 22.53, -1.12, 100.24, 22.53, -1.12, 100.24, 0.0, -16.09, 117.62], 0.28, (1, 2, 3)),
        EmoteFrame([20.78, 27.0, 36.02, 22.53, -1.12, 100.24, 22.53, -1.12, 100.24, 0.0, -16.09, 117.62], 0.18, (1, 2, 3)),
        EmoteFrame([20.78, 43.0, 36.02, 22.53, -1.12, 100.24, 22.53, -1.12, 100.24, 0.0, -16.09, 117.62], 0.18, (1, 2, 3)),
        EmoteFrame([0.0, 51.0, 62.0, 22.53, -1.12, 100.24, 22.53, -1.12, 100.24, 0.0, -16.09, 117.62], 0.18, (1, 2, 3)),
        EmoteFrame([-20.78, 43.0, 87.98, 22.53, -1.12, 100.24, 22.53, -1.12, 100.24, 0.0, -16.09, 117.62], 0.18, (1, 2, 3)),
        EmoteFrame([-20.78, 27.0, 87.98, 22.53, -1.12, 100.24, 22.53, -1.12, 100.24, 0.0, -16.09, 117.62], 0.18, (1, 2, 3)),
        EmoteFrame([0.0, 19.0, 62.0, 22.53, -1.12, 100.24, 22.53, -1.12, 100.24, 0.0, -16.09, 117.62], 0.18, (1, 2, 3)),
        EmoteFrame([20.78, 27.0, 36.02, 22.53, -1.12, 100.24, 22.53, -1.12, 100.24, 0.0, -16.09, 117.62], 0.18, (1, 2, 3)),
        EmoteFrame([20.78, 43.0, 36.02, 22.53, -1.12, 100.24, 22.53, -1.12, 100.24, 0.0, -16.09, 117.62], 0.18, (1, 2, 3)),
        EmoteFrame([0.0, 51.0, 62.0, 22.53, -1.12, 100.24, 22.53, -1.12, 100.24, 0.0, -16.09, 117.62], 0.18, (1, 2, 3)),
        EmoteFrame([-20.78, 43.0, 87.98, 22.53, -1.12, 100.24, 22.53, -1.12, 100.24, 0.0, -16.09, 117.62], 0.18, (1, 2, 3)),
        EmoteFrame([-20.78, 27.0, 87.98, 22.53, -1.12, 100.24, 22.53, -1.12, 100.24, 0.0, -16.09, 117.62], 0.18, (1, 2, 3)),
        EmoteFrame([0.0, 19.0, 62.0, 22.53, -1.12, 100.24, 22.53, -1.12, 100.24, 0.0, -16.09, 117.62], 0.18, (1, 2, 3)),
        # Plant RF, return to neutral
        EmoteFrame([0.0, -0.73, 80.13, 22.53, -1.12, 100.24, 22.53, -1.12, 100.24, 0.0, -16.09, 117.62], 0.28, (0, 1, 2, 3)),
        EmoteFrame(NEUTRAL_POSE, 0.28, (0, 1, 2, 3)),
    ],
    "fortnite": [
        # Looped 4-leg body sway, crouch & yaw twist (no leg lifts, slower tempo)
        EmoteFrame([-6.65, 26.0, 118.0, 8.65, -0.11, 114.5, 6.65, 26.0, 118.0, -8.65, -0.11, 114.5], 0.42, (0, 1, 2, 3)),
        EmoteFrame([-21.11, -12.49, 94.73, 20.82, -10.68, 88.86, -33.38, -12.83, 95.48, 29.21, -10.01, 83.97], 0.42, (0, 1, 2, 3)),
        EmoteFrame([8.65, -0.11, 114.5, -6.65, 26.0, 118.0, -8.65, -0.11, 114.5, 6.65, 26.0, 118.0], 0.42, (0, 1, 2, 3)),
        EmoteFrame([20.82, -10.68, 88.86, -21.11, -12.49, 94.73, 29.21, -10.01, 83.97, -33.38, -12.83, 95.48], 0.42, (0, 1, 2, 3)),
        EmoteFrame([-6.65, 26.0, 118.0, 8.65, -0.11, 114.5, 6.65, 26.0, 118.0, -8.65, -0.11, 114.5], 0.42, (0, 1, 2, 3)),
        EmoteFrame([-21.11, -12.49, 94.73, 20.82, -10.68, 88.86, -33.38, -12.83, 95.48, 29.21, -10.01, 83.97], 0.42, (0, 1, 2, 3)),
        EmoteFrame([8.65, -0.11, 114.5, -6.65, 26.0, 118.0, -8.65, -0.11, 114.5, 6.65, 26.0, 118.0], 0.42, (0, 1, 2, 3)),
        EmoteFrame([20.82, -10.68, 88.86, -21.11, -12.49, 94.73, 29.21, -10.01, 83.97, -33.38, -12.83, 95.48], 0.42, (0, 1, 2, 3)),
        EmoteFrame(NEUTRAL_POSE, 0.40, (0, 1, 2, 3)),
    ],
    "star": [
        # Enter tripod_rf pose (CoM inside LF-RB-LB triangle, +31.0 mm margin)
        EmoteFrame(TRIPOD_RF_POSE, 0.32, (0, 1, 2, 3)),
        # Lift RF slightly above vertex 0, then touch floor (y_leg = -69.5 mm)
        EmoteFrame([0.0, 8.89, 78.98, 22.53, -1.12, 100.24, 22.53, -1.12, 100.24, 0.0, -16.09, 117.62], 0.24, (1, 2, 3)),
        EmoteFrame([0.0, -2.8, 67.95, 22.53, -1.12, 100.24, 22.53, -1.12, 100.24, 0.0, -16.09, 117.62], 0.18, (1, 2, 3)),
        # Trace 5-pointed star on floor (LF, RB, LB completely stationary)
        EmoteFrame([-4.62, 0.41, 90.58, 22.53, -1.12, 100.24, 22.53, -1.12, 100.24, 0.0, -16.09, 117.62], 0.20, (1, 2, 3)),
        EmoteFrame([-12.15, -2.59, 106.02, 22.53, -1.12, 100.24, 22.53, -1.12, 100.24, 0.0, -16.09, 117.62], 0.20, (1, 2, 3)),
        EmoteFrame([3.16, -0.11, 97.59, 22.53, -1.12, 100.24, 22.53, -1.12, 100.24, 0.0, -16.09, 117.62], 0.20, (1, 2, 3)),
        EmoteFrame([13.88, 0.03, 83.43, 22.53, -1.12, 100.24, 22.53, -1.12, 100.24, 0.0, -16.09, 117.62], 0.20, (1, 2, 3)),
        EmoteFrame([0.0, 0.26, 86.14, 22.53, -1.12, 100.24, 22.53, -1.12, 100.24, 0.0, -16.09, 117.62], 0.20, (1, 2, 3)),
        EmoteFrame([-13.88, 0.03, 83.43, 22.53, -1.12, 100.24, 22.53, -1.12, 100.24, 0.0, -16.09, 117.62], 0.20, (1, 2, 3)),
        EmoteFrame([-3.16, -0.11, 97.59, 22.53, -1.12, 100.24, 22.53, -1.12, 100.24, 0.0, -16.09, 117.62], 0.20, (1, 2, 3)),
        EmoteFrame([12.15, -2.59, 106.02, 22.53, -1.12, 100.24, 22.53, -1.12, 100.24, 0.0, -16.09, 117.62], 0.20, (1, 2, 3)),
        EmoteFrame([4.62, 0.41, 90.58, 22.53, -1.12, 100.24, 22.53, -1.12, 100.24, 0.0, -16.09, 117.62], 0.20, (1, 2, 3)),
        EmoteFrame([0.0, -2.8, 67.95, 22.53, -1.12, 100.24, 22.53, -1.12, 100.24, 0.0, -16.09, 117.62], 0.20, (1, 2, 3)),
        # Lift RF slightly and plant back in tripod_rf (stay in tripod_rf, do not return to neutral)
        EmoteFrame([0.0, 8.89, 78.98, 22.53, -1.12, 100.24, 22.53, -1.12, 100.24, 0.0, -16.09, 117.62], 0.18, (1, 2, 3)),
        EmoteFrame(TRIPOD_RF_POSE, 0.24, (0, 1, 2, 3)),
    ],
    "easter": [
        # Return to home, simultaneously shift CoM opposite to RF (-24,-24 mm) and raise RF(0,45,0), hold 2.0s, reset to home
        EmoteFrame(NEUTRAL_POSE, 0.35, (0, 1, 2, 3)),
        EmoteFrame([0.0, 45.0, 0.0, 20.66, -0.01, 89.02, 20.66, -0.01, 89.02, 0.0, -9.24, 113.68], 0.35, (1, 2, 3)),
        EmoteFrame([0.0, 45.0, 0.0, 20.66, -0.01, 89.02, 20.66, -0.01, 89.02, 0.0, -9.24, 113.68], 2.00, (1, 2, 3)),
        EmoteFrame(NEUTRAL_POSE, 0.35, (0, 1, 2, 3)),
    ],
}

SMOOTH_EASE_EMOTES: set[str] = {"greeting", "fortnite", "easter"}

EMOTES: dict[str, list[EmoteFrame]] = {
    name: interpolate_emote_frames(
        kf,
        start_angles=NEUTRAL_POSE,
        step_s=DEFAULT_INTERP_STEP_S,
        smooth_ease=(name in SMOOTH_EASE_EMOTES),
    )
    for name, kf in EMOTE_KEYFRAMES.items()
}


def resolve_emote_name(name: str) -> str | None:
    return EMOTE_ALIASES.get(name.strip().lower())
