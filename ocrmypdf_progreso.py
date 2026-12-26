# -*- coding: utf-8 -*-
"""Kromaĵo (plugin) por ocrmypdf: sendas la progreson al Tekstrekonilo.

Ĉiu ĝisdatigo de progreso estas skribata al stderr kiel unu linio:
    @@PROGRESO<TAB>priskribo<TAB>unuo<TAB>sumo<TAB>nuna
Tekstrekonilo legas tiujn liniojn kaj movas la progresbreton de la ero.
"""
import sys

from ocrmypdf import hookimpl


class ProgresoBreto:
    """Progresbreto kongrua kun la protokolo ProgressBar de ocrmypdf."""

    def __init__(self, *, total=None, desc=None, unit=None, disable=False, **kwargs):
        self.sumo = total
        self.priskribo = desc or ""
        self.unuo = unit or ""
        self.nuna = 0

    def _sendi(self):
        sumo = "" if self.sumo is None else str(self.sumo)
        sys.stderr.write("@@PROGRESO\t%s\t%s\t%s\t%s\n"
                         % (self.priskribo, self.unuo, sumo, self.nuna))
        sys.stderr.flush()

    def __enter__(self):
        self._sendi()
        return self

    def __exit__(self, tipo, valoro, spuro):
        self._sendi()
        return False

    def update(self, n=1, *, completed=None):
        if completed is not None:
            self.nuna = completed
        else:
            self.nuna += n
        self._sendi()


@hookimpl
def get_progressbar_class():
    return ProgresoBreto
