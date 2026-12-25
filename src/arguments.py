"""Русские подписи и диагностика параметров консольных утилит."""
import argparse
from pathlib import Path
import sys


class Parser(argparse.ArgumentParser):
    def __init__(self, **kwargs):
        super().__init__(**kwargs,add_help=False,usage=argparse.SUPPRESS)
        self._positionals.title = 'Источник'
        self._optionals.title = 'Параметры'
        self.add_argument('-h','--help',action='help',help='показать справку')

    def error(self, message):
        folder = Path(sys.argv[0]).resolve().parent.name
        script = Path(sys.argv[0]).name
        self.exit(2, f'Проверьте параметры. Справка доступна по команде python {folder}/{script} --help\n')
