"""Apple board identifiers supported by the Aurora Ubuntu application port."""

BOARDS = {"j773g": "t8132", "j575c": "t6041"}
DEFAULT_BOARD = "j773g"


def stage2(board):
    if board not in BOARDS:
        raise ValueError("Unsupported Apple board")
    return f"esp/m1n1/boot-{board}.bin", f"esp/m1n1/boot-ctxr-{board}.bin"
