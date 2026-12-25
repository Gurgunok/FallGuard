"""Русские подписи и диагностика параметров консольных утилит."""
import argparse


class Parser(argparse.ArgumentParser):
    def __init__(self, **kwargs):
        super().__init__(**kwargs,add_help=False,usage=argparse.SUPPRESS)
        self._positionals.title = 'Источник'
        self._optionals.title = 'Параметры'
        self.add_argument('-h','--help',action='help',help='показать справку')

    def error(self, message):
        self.exit(2, f'Проверьте параметры. Справка доступна по команде python src/{self.prog} --help\n')
