"""Console progress remains visible while a local inference blocks."""
import threading


class ProgressReporter:
    def __init__(self,interval=25,write=None):
        self.interval=interval
        self.write=write or (lambda message:print(message,flush=True))
        self.stop=threading.Event()
        self.current='Подготовка книги и проверка локальной модели'

    def __call__(self,phase,index,total,location):
        name={'prepare':'Подготовка','translate':'Перевод','review':'Проверка и исправления',
              'deferred':'Фрагмент в очереди восстановления; перевод продолжается',
              'repair':'Автоматическое восстановление','untranslated':'Сохранён оригинал; место отмечено в отчёте',
              'proofread':'Финальная вычитка','verify':'Сборка и проверка ресурсов'}.get(phase,phase)
        self.current=f'{name}: {index}/{total} · {location}'
        self.write(self.current)

    def __enter__(self):
        self.thread=threading.Thread(target=self.heartbeat,daemon=True)
        self.thread.start()
        return self

    def heartbeat(self):
        while not self.stop.wait(self.interval):
            self.write('Работа продолжается · '+self.current+' · ожидаем ответ или завершение проверки')

    def __exit__(self,*args):
        self.stop.set()
        self.thread.join(timeout=2)
