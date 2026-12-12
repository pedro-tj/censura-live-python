"""Censura de áudio em tempo real para lives.

Ouve o microfone, transcreve offline com Vosk (resultado parcial, enquanto
você ainda fala) e entrega o áudio atrasado por um buffer — assim, quando
uma palavra da lista (palavras.txt) é detectada, dá tempo de silenciar ou
bipar o trecho ANTES de ele sair no OBS.

Uso:
    python censura_live.py            # abre a janelinha
    python censura_live.py --sem-gui  # só terminal

No OBS, aponte a entrada de áudio para a saída virtual que recebe este
programa (PipeWire/QpwGraph ou PulseAudio).
"""
from __future__ import annotations

import argparse
import json
import queue
import sys
import threading
import time
from pathlib import Path

import numpy as np

from censura import BufferAtraso, Detector, carregar_palavras

SAMPLE_RATE = 16000
BLOCKSIZE = 2000          # 125 ms por bloco: parcial rápido, atraso fino
ATRASO = 0.9              # segundos de buffer antes de entregar ao OBS
AQUI = Path(__file__).parent


class Censor:
    """Motor: microfone -> Vosk (parcial) -> buffer de atraso -> saída."""

    def __init__(self, ao_censurar=None, ao_transcrever=None):
        self.detector = Detector(carregar_palavras(AQUI / "palavras.txt"))
        self.buffer = BufferAtraso(ATRASO)
        self.ao_censurar = ao_censurar or (lambda palavra: None)
        self.ao_transcrever = ao_transcrever or (lambda texto: None)
        self.modo = "bipe"          # "bipe" ou "silencio"
        self.rodando = False
        self._fila: queue.Queue[bytes] = queue.Queue()
        self._ja_censuradas: set[str] = set()   # evita bipar a mesma palavra do parcial várias vezes

    # -- áudio ------------------------------------------------------------
    def _callback(self, indata, frames, tempo, status):
        if status:
            print(status, file=sys.stderr)
        self._fila.put(bytes(indata))

    def _bipe(self, nbytes: int) -> bytes:
        amostras = nbytes // 2
        t = np.arange(amostras) / SAMPLE_RATE
        onda = np.sin(2 * np.pi * 800 * t) * 6000
        fade = min(amostras // 4, 400)
        if fade:
            onda[:fade] *= np.linspace(0, 1, fade)
            onda[-fade:] *= np.linspace(1, 0, fade)
        return onda.astype(np.int16).tobytes()

    # -- laço principal ----------------------------------------------------
    def rodar(self):
        import sounddevice as sd
        from vosk import KaldiRecognizer, Model

        modelo = AQUI / "model"
        if not modelo.exists():
            raise SystemExit(
                "Modelo do Vosk não encontrado. Baixe o vosk-model-small-pt-br "
                "de https://alphacephei.com/vosk/models e extraia como 'model' "
                "na pasta do projeto."
            )
        modelo_vosk = Model(str(modelo))
        rec = KaldiRecognizer(modelo_vosk, SAMPLE_RATE)
        rec.SetWords(True)
        # Segundo reconhecedor, só com as palavras proibidas na gramática:
        # ele não precisa entender a frase, só escutar essas palavras —
        # detecta mais rápido e escapa menos que o reconhecedor geral.
        gramatica = json.dumps(self.detector.palavras + ["[unk]"])
        rec_censura = KaldiRecognizer(modelo_vosk, SAMPLE_RATE, gramatica)
        self.rodando = True

        with sd.RawInputStream(samplerate=SAMPLE_RATE, blocksize=BLOCKSIZE,
                               dtype="int16", channels=1, latency="low", callback=self._callback), \
             sd.RawOutputStream(samplerate=SAMPLE_RATE, blocksize=BLOCKSIZE, channels=1, dtype="int16", latency="low") as saida:
            while self.rodando:
                try:
                    bloco = self._fila.get(timeout=0.1)
                except queue.Empty:
                    bloco = None
                agora = time.monotonic()
                if bloco is not None:
                    self.buffer.empurrar(agora, bloco)
                    self._ouvir(rec, rec_censura, bloco, agora)
                for audio, censurar in self.buffer.retirar(agora):
                    if censurar:
                        audio = self._bipe(len(audio)) if self.modo == "bipe" else b"\x00" * len(audio)
                    saida.write(audio)

    def _ouvir(self, rec, rec_censura, bloco: bytes, agora: float):
        if rec.AcceptWaveform(bloco):
            texto = json.loads(rec.Result()).get("text", "")
            self._ja_censuradas.clear()
            if texto:
                self.ao_transcrever(texto)
                self._verificar(texto, agora)
        else:
            parcial = json.loads(rec.PartialResult()).get("partial", "")
            if parcial:
                self._verificar(parcial, agora)
        # o reconhecedor de censura ouve o mesmo bloco, em paralelo
        if rec_censura.AcceptWaveform(bloco):
            texto = json.loads(rec_censura.Result()).get("text", "")
        else:
            texto = json.loads(rec_censura.PartialResult()).get("partial", "")
        if texto:
            self._verificar(texto, agora)

    def _verificar(self, texto: str, agora: float):
        for palavra in self.detector.procurar(texto):
            if palavra in self._ja_censuradas:
                continue
            self._ja_censuradas.add(palavra)
            self.buffer.censurar(agora)
            self.ao_censurar(palavra)

    def parar(self):
        self.rodando = False


# --------------------------------------------------------------------------
# Janelinha (tkinter, já vem com o Python)
# --------------------------------------------------------------------------
def janela():
    import tkinter as tk
    from tkinter import scrolledtext, ttk

    raiz = tk.Tk()
    raiz.title("Censura Live")
    raiz.geometry("420x480")

    estado = tk.Label(raiz, text="Desligado", font=("", 14, "bold"))
    estado.pack(pady=10)

    registro = scrolledtext.ScrolledText(raiz, height=16, state="disabled")
    registro.pack(fill="both", expand=True, padx=10)

    def escrever(linha: str):
        def _():
            registro.configure(state="normal")
            registro.insert("end", linha + "\n")
            registro.see("end")
            registro.configure(state="disabled")
        raiz.after(0, _)

    censor = Censor(
        ao_censurar=lambda p: escrever(f"⚠️ CENSURADO: {p}"),
        ao_transcrever=lambda t: escrever(f"Você disse: {t}"),
    )
    fio: threading.Thread | None = None

    def ligar_desligar():
        nonlocal fio
        if censor.rodando:
            censor.parar()
            estado.configure(text="Desligado")
            botao.configure(text="Ligar censura")
        else:
            fio = threading.Thread(target=_rodar, daemon=True)
            fio.start()
            estado.configure(text=f"Ligado — atraso de {ATRASO:.1f}s")
            botao.configure(text="Desligar")

    def _rodar():
        try:
            censor.rodar()
        except SystemExit as e:
            escrever(str(e))
            raiz.after(0, lambda: estado.configure(text="Desligado"))
        except Exception as e:  # microfone/modelo
            escrever(f"Erro: {e}")
            raiz.after(0, lambda: estado.configure(text="Desligado"))

    botao = ttk.Button(raiz, text="Ligar censura", command=ligar_desligar)
    botao.pack(pady=8)

    modo = tk.StringVar(value="bipe")
    for valor, rotulo in (("bipe", "Bipe"), ("silencio", "Silêncio")):
        ttk.Radiobutton(raiz, text=rotulo, value=valor, variable=modo,
                        command=lambda: setattr(censor, "modo", modo.get())).pack()

    tk.Label(raiz, text=f"{len(censor.detector.palavras)} palavras em palavras.txt").pack(pady=6)
    raiz.mainloop()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sem-gui", action="store_true", help="rodar só no terminal")
    args = parser.parse_args()
    if args.sem_gui:
        censor = Censor(
            ao_censurar=lambda p: print(f"⚠️ [CENSURADO] {p}"),
            ao_transcrever=lambda t: print(f"Você disse: {t}"),
        )
        print(f"🎙️ Censura ativa ({len(censor.detector.palavras)} palavras, atraso {ATRASO}s). Ctrl+C para sair.")
        try:
            censor.rodar()
        except KeyboardInterrupt:
            print("\nEncerrando.")
    else:
        janela()


if __name__ == "__main__":
    main()
