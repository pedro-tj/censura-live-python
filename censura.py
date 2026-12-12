"""Núcleo da censura: detecção de palavras e buffer de atraso.

Sem dependência de áudio nem de Vosk, para poder ser testado sozinho.
"""
from __future__ import annotations

import re
import unicodedata
from collections import deque
from pathlib import Path


def normalizar(texto: str) -> str:
    """minúsculas, sem acento, só letras/números/espaço."""
    texto = unicodedata.normalize("NFKD", texto.lower())
    texto = "".join(c for c in texto if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9 ]+", " ", texto)).strip()


def carregar_palavras(caminho: str | Path) -> list[str]:
    palavras = []
    for linha in Path(caminho).read_text(encoding="utf-8").splitlines():
        linha = linha.strip()
        if linha and not linha.startswith("#"):
            palavras.append(normalizar(linha))
    return [p for p in palavras if p]


class Detector:
    """Procura palavras proibidas no texto transcrito (parcial ou final)."""

    def __init__(self, palavras: list[str]):
        self.palavras = palavras
        self._padrao = (
            re.compile(r"\b(" + "|".join(re.escape(p) for p in sorted(palavras, key=len, reverse=True)) + r")\b")
            if palavras else None
        )

    def procurar(self, texto: str) -> list[str]:
        if not self._padrao:
            return []
        return self._padrao.findall(normalizar(texto))


class BufferAtraso:
    """Segura o áudio por `atraso` segundos antes de entregar.

    É o que permite censurar ANTES de o palavrão sair no ar: o reconhecedor
    ouve o áudio na hora, mas o OBS só recebe o áudio atrasado. Quando uma
    palavra é detectada, marca-se uma janela de silêncio/bipe na linha do
    tempo da saída.
    """

    def __init__(self, atraso: float = 1.5):
        self.atraso = atraso
        self._fila: deque[tuple[float, bytes]] = deque()  # (instante de entrada, bloco)
        self._janelas: list[tuple[float, float]] = []     # (início, fim) na linha de entrada

    def empurrar(self, instante: float, bloco: bytes) -> None:
        self._fila.append((instante, bloco))

    def censurar(self, instante: float, duracao: float = 0.9, antes: float = 0.35) -> None:
        """Silencia o trecho ao redor do instante em que a palavra foi ouvida."""
        self._janelas.append((instante - antes, instante - antes + duracao))

    def _censurado(self, instante: float) -> bool:
        return any(inicio <= instante <= fim for inicio, fim in self._janelas)

    def retirar(self, agora: float) -> list[tuple[bytes, bool]]:
        """Blocos prontos para sair: [(áudio, censurar?)] já atrasados."""
        prontos = []
        while self._fila and agora - self._fila[0][0] >= self.atraso:
            instante, bloco = self._fila.popleft()
            prontos.append((bloco, self._censurado(instante)))
        # limpa janelas velhas
        self._janelas = [(i, f) for i, f in self._janelas if f >= agora - self.atraso - 5]
        return prontos
