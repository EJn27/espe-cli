"""Presentación de valores externos en la terminal."""

import re
from unicodedata import category

# CSI controla el cursor y los estilos. OSC incluye títulos de ventana e hipervínculos.
_CSI = re.compile(r"(?:\x1b\[|\x9b)[0-?]*[ -/]*[@-~]")
_OSC = re.compile(r"(?:\x1b\]|\x9d)[^\x1b\x07\x9c\x9d]*(?:\x07|\x1b\\|\x9c)")
_UNIONES = "\u200c\u200d"


def preparar_texto_terminal(texto: str) -> str:
    """Prepara un valor para una sola línea sin alterar el dato de origen."""
    if texto.isprintable():
        return texto.strip()

    texto = _CSI.sub("", _OSC.sub("", texto))
    caracteres = []
    for caracter in texto:
        if caracter.isspace():
            caracteres.append(" ")
        elif caracter in _UNIONES or category(caracter) not in {"Cc", "Cf", "Cs"}:
            caracteres.append(caracter)
    # Las uniones internas son significativas en algunas escrituras y emojis.
    return " ".join("".join(caracteres).split()).strip(" " + _UNIONES)
