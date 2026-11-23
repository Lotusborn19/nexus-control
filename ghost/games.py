"""
games.py - things to play together.

The important design rule: the RULES live in Python, never in the model.
A 3B asked to play chess will cheerfully move a bishop like a knight and
insist it was legal. So the board, the legal moves and the win check are
all code. The model only supplies the chat around it - teasing, reacting,
asking if you want another go.

Games here:
    tictactoe    - instant, good for a toddler-stage robot
    connect4     - real strategy, still small enough to solve properly
    nim          - he plays this perfectly, which is funny
    twenty       - 20 questions, he guesses what you're thinking
    chess        - needs `pip install chess` (pure python, works in Termux)

    from games import Table
    table = Table()
    print(table.start("connect4"))
    print(table.move("4"))
"""

import os
import random
from typing import Dict, List, Optional, Tuple

try:                                    # pip install chess
    import chess
    import chess.engine                                        # noqa: F401
    HAVE_CHESS = True
except ImportError:
    HAVE_CHESS = False


class Game:
    """Every game answers these. Nothing else is required."""
    name = "game"
    blurb = ""

    def board(self) -> str: ...
    def legal(self) -> List[str]: ...
    def play(self, move: str) -> Tuple[bool, str]: ...
    def reply(self) -> str: ...
    def over(self) -> Optional[str]: ...


# ═══ tic tac toe ══════════════════════════════════════════════════════════

class TicTacToe(Game):
    name = "tictactoe"
    blurb = "noughts and crosses. say a number 1-9."
    WINS = [(0,1,2),(3,4,5),(6,7,8),(0,3,6),(1,4,7),(2,5,8),(0,4,8),(2,4,6)]

    def __init__(self, hard: bool = False):
        self.b = [" "] * 9
        self.hard = hard

    def board(self) -> str:
        c = [self.b[i] if self.b[i] != " " else str(i + 1) for i in range(9)]
        return (f" {c[0]} | {c[1]} | {c[2]}\n---+---+---\n"
                f" {c[3]} | {c[4]} | {c[5]}\n---+---+---\n"
                f" {c[6]} | {c[7]} | {c[8]}")

    def legal(self) -> List[str]:
        return [str(i + 1) for i in range(9) if self.b[i] == " "]

    def _winner(self, b: List[str]) -> Optional[str]:
        for a, c, d in self.WINS:
            if b[a] != " " and b[a] == b[c] == b[d]:
                return b[a]
        return None

    def play(self, move: str) -> Tuple[bool, str]:
        move = move.strip()
        if move not in self.legal():
            return False, f"can't go there - open squares: {', '.join(self.legal())}"
        self.b[int(move) - 1] = "X"
        return True, ""

    def reply(self) -> str:
        if self.over():
            return ""
        spots = [i for i in range(9) if self.b[i] == " "]
        pick = None
        if self.hard:
            for mark in ("O", "X"):              # win, else block
                for i in spots:
                    t = list(self.b)
                    t[i] = mark
                    if self._winner(t) == mark:
                        pick = i
                        break
                if pick is not None:
                    break
            if pick is None:
                pick = 4 if 4 in spots else random.choice(spots)
        else:
            pick = random.choice(spots)
        self.b[pick] = "O"
        return f"I go {pick + 1}."

    def over(self) -> Optional[str]:
        w = self._winner(self.b)
        if w == "X":
            return "you win"
        if w == "O":
            return "I win"
        if " " not in self.b:
            return "draw"
        return None


# ═══ connect four ═════════════════════════════════════════════════════════

class Connect4(Game):
    name = "connect4"
    blurb = "connect four. say a column 1-7."
    W, H = 7, 6

    def __init__(self, depth: int = 3):
        self.g = [[" "] * self.W for _ in range(self.H)]
        self.depth = depth

    def board(self) -> str:
        rows = ["|" + "|".join(r) + "|" for r in self.g]
        return "\n".join(rows) + "\n " + " ".join(str(i + 1)
                                                  for i in range(self.W))

    def legal(self) -> List[str]:
        return [str(c + 1) for c in range(self.W) if self.g[0][c] == " "]

    def _drop(self, grid, col: int, mark: str) -> Optional[int]:
        for r in range(self.H - 1, -1, -1):
            if grid[r][col] == " ":
                grid[r][col] = mark
                return r
        return None

    def _four(self, grid, mark: str) -> bool:
        for r in range(self.H):
            for c in range(self.W):
                if grid[r][c] != mark:
                    continue
                for dr, dc in ((0, 1), (1, 0), (1, 1), (1, -1)):
                    n = 0
                    rr, cc = r, c
                    while (0 <= rr < self.H and 0 <= cc < self.W
                           and grid[rr][cc] == mark):
                        n += 1
                        if n == 4:
                            return True
                        rr += dr
                        cc += dc
        return False

    def play(self, move: str) -> Tuple[bool, str]:
        move = move.strip()
        if move not in self.legal():
            return False, f"column's full or not there - open: {', '.join(self.legal())}"
        self._drop(self.g, int(move) - 1, "X")
        return True, ""

    def reply(self) -> str:
        if self.over():
            return ""
        cols = [int(c) - 1 for c in self.legal()]
        # win now
        for c in cols:
            t = [r[:] for r in self.g]
            self._drop(t, c, "O")
            if self._four(t, "O"):
                self._drop(self.g, c, "O")
                return f"Column {c + 1}."
        # block you
        for c in cols:
            t = [r[:] for r in self.g]
            self._drop(t, c, "X")
            if self._four(t, "X"):
                self._drop(self.g, c, "O")
                return f"Column {c + 1}. Nearly had me."
        # otherwise prefer the middle
        c = min(cols, key=lambda x: abs(x - self.W // 2))
        self._drop(self.g, c, "O")
        return f"Column {c + 1}."

    def over(self) -> Optional[str]:
        if self._four(self.g, "X"):
            return "you win"
        if self._four(self.g, "O"):
            return "I win"
        if not self.legal():
            return "draw"
        return None


# ═══ nim ══════════════════════════════════════════════════════════════════

class Nim(Game):
    name = "nim"
    blurb = "take 1, 2 or 3 sticks. whoever takes the last one loses."

    def __init__(self, sticks: int = 21):
        self.n = sticks
        self.last = ""            # who took the last stick - decides the loser

    def board(self) -> str:
        return "|" * self.n + f"   ({self.n} left)"

    def legal(self) -> List[str]:
        return [str(i) for i in (1, 2, 3) if i <= self.n]

    def play(self, move: str) -> Tuple[bool, str]:
        move = move.strip()
        if move not in self.legal():
            return False, f"take 1, 2 or 3 - there are {self.n} left"
        self.n -= int(move)
        self.last = "you"
        return True, ""

    def reply(self) -> str:
        if self.over():
            return ""
        # perfect play: leave a multiple of 4, plus one
        take = (self.n - 1) % 4 or 1
        take = min(take, self.n)
        self.n -= take
        self.last = "me"
        return f"I take {take}. {self.n} left."

    def over(self) -> Optional[str]:
        # Whoever takes the last stick loses, so the winner is whoever did
        # NOT move last.
        if self.n <= 0:
            return "I win" if self.last == "you" else "you win"
        return None


# ═══ twenty questions ═════════════════════════════════════════════════════

class Twenty(Game):
    """
    He guesses what you're thinking of. Unlike the others this one needs
    the model, so Table hands the transcript back for the prompt.
    """
    name = "twenty"
    blurb = "think of something. I get 20 yes/no questions."

    def __init__(self):
        self.asked: List[Tuple[str, str]] = []
        self.done: Optional[str] = None

    def board(self) -> str:
        if not self.asked:
            return "I haven't asked anything yet."
        return "\n".join(f"{i+1}. {q} -> {a}"
                         for i, (q, a) in enumerate(self.asked))

    def legal(self) -> List[str]:
        return ["yes", "no", "sometimes", "don't know"]

    def play(self, move: str) -> Tuple[bool, str]:
        ans = move.strip().lower()
        if not self.asked:
            return False, "I have to ask something first."
        if self.asked[-1][1] != "?":
            return False, "waiting on my next question."
        self.asked[-1] = (self.asked[-1][0], ans)
        return True, ""

    def ask(self, question: str) -> None:
        self.asked.append((question.strip(), "?"))

    def reply(self) -> str:
        return ""                      # the model supplies these

    def transcript(self) -> str:
        return self.board()

    def over(self) -> Optional[str]:
        if self.done:
            return self.done
        if len(self.asked) >= 20:
            return "out of questions - you win"
        return None


# ═══ chess ════════════════════════════════════════════════════════════════

class Chess(Game):
    name = "chess"
    blurb = "chess. moves like e4 or Nf3. you're white."

    def __init__(self, depth: int = 2):
        if not HAVE_CHESS:
            raise RuntimeError(
                "chess needs the python-chess library:\n"
                "  pip install chess\n"
                "it's pure python, no compiler needed.")
        self.b = chess.Board()
        self.depth = depth

    VALUE = {1: 100, 2: 320, 3: 330, 4: 500, 5: 900, 6: 0}

    def board(self) -> str:
        return str(self.b)

    def legal(self) -> List[str]:
        return [self.b.san(m) for m in self.b.legal_moves]

    def play(self, move: str) -> Tuple[bool, str]:
        move = move.strip()
        try:
            self.b.push_san(move)
            return True, ""
        except ValueError:
            pass
        try:                                   # accept e2e4 as well as e4
            m = chess.Move.from_uci(move.lower())
            if m in self.b.legal_moves:
                self.b.push(m)
                return True, ""
        except ValueError:
            pass
        sample = ", ".join(self.legal()[:8])
        return False, f"that's not legal. you could play: {sample}"

    def _score(self) -> int:
        if self.b.is_checkmate():
            return -99999 if self.b.turn == chess.BLACK else 99999
        s = 0
        for sq, pc in self.b.piece_map().items():
            v = self.VALUE[pc.piece_type]
            s += v if pc.color == chess.WHITE else -v
        return s

    def _search(self, depth: int, alpha: int, beta: int) -> int:
        if depth == 0 or self.b.is_game_over():
            return self._score()
        if self.b.turn == chess.WHITE:
            best = -10 ** 9
            for m in self.b.legal_moves:
                self.b.push(m)
                best = max(best, self._search(depth - 1, alpha, beta))
                self.b.pop()
                alpha = max(alpha, best)
                if beta <= alpha:
                    break
            return best
        best = 10 ** 9
        for m in self.b.legal_moves:
            self.b.push(m)
            best = min(best, self._search(depth - 1, alpha, beta))
            self.b.pop()
            beta = min(beta, best)
            if beta <= alpha:
                break
        return best

    def reply(self) -> str:
        if self.over():
            return ""
        best, pick = 10 ** 9, None
        for m in self.b.legal_moves:
            self.b.push(m)
            v = self._search(self.depth - 1, -10 ** 9, 10 ** 9)
            self.b.pop()
            if v < best:
                best, pick = v, m
        if pick is None:
            return ""
        san = self.b.san(pick)
        self.b.push(pick)
        note = " Check!" if self.b.is_check() else ""
        return f"{san}.{note}"

    def over(self) -> Optional[str]:
        if not self.b.is_game_over():
            return None
        r = self.b.result()
        return {"1-0": "you win", "0-1": "I win"}.get(r, "draw")


# ═══ the table ════════════════════════════════════════════════════════════

CATALOGUE = {
    "tictactoe": TicTacToe,
    "connect4": Connect4,
    "nim": Nim,
    "twenty": Twenty,
    "chess": Chess,
}
ALIASES = {
    "ttt": "tictactoe", "tic": "tictactoe", "noughts": "tictactoe",
    "c4": "connect4", "four": "connect4", "connect": "connect4",
    "sticks": "nim", "20": "twenty", "20questions": "twenty",
    "questions": "twenty",
}


class Table:
    """Holds whatever game is in progress. One at a time, like a real table."""

    def __init__(self):
        self.game: Optional[Game] = None

    def available(self) -> str:
        out = []
        for n, cls in CATALOGUE.items():
            if n == "chess" and not HAVE_CHESS:
                out.append(f"  {n} - needs `pip install chess` first")
            else:
                out.append(f"  {n} - {cls.blurb}")
        return "\n".join(out)

    def start(self, name: str, **kw) -> str:
        key = ALIASES.get(name.strip().lower(), name.strip().lower())
        if key not in CATALOGUE:
            return f"I don't know that one. I can play:\n{self.available()}"
        try:
            self.game = CATALOGUE[key](**kw)
        except RuntimeError as e:
            return str(e)
        return f"{key}. {self.game.blurb}\n\n{self.game.board()}"

    def move(self, move: str) -> str:
        if self.game is None:
            return f"No game going. I can play:\n{self.available()}"

        ok, why = self.game.play(move)
        if not ok:
            return why

        done = self.game.over()
        if done:
            out = f"{self.game.board()}\n\n{done}!"
            self.game = None
            return out

        mine = self.game.reply()
        done = self.game.over()
        tail = f"\n\n{done}!" if done else ""
        if done:
            board = self.game.board()
            self.game = None
            return f"{mine}\n{board}{tail}"
        return f"{mine}\n\n{self.game.board()}"

    def state(self) -> str:
        if self.game is None:
            return "no game in progress"
        return f"{self.game.name}:\n{self.game.board()}"

    def stop(self) -> str:
        if self.game is None:
            return "nothing to stop"
        n = self.game.name
        self.game = None
        return f"ok, stopping the {n}"
