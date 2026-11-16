from collections.abc import Iterable

class Token:
    form: str
    tag: str

class Kiwi:
    def __init__(self, num_workers: int = ...) -> None: ...
    def tokenize(self, text: str) -> Iterable[Token]: ...
