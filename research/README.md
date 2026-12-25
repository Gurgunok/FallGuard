# Подготовка данных и повторение опытов

Эти сценарии не нужны для запуска FallGuard. Проверки приложения работают на временных базах, с имитаторами и небольшими программными примерами. Для личного ролика достаточно [инструкции пользователя](../docs/user-guide.md). Чтобы не перезаписать результаты другого опыта, используйте отдельную копию проекта для исследований.

После установки откройте PowerShell в корне клона. Сначала ознакомьтесь с [условиями использования наборов и моделей](../docs/third-party-notices.md). В Git нет исходных видео, разметки, архивов наборов, файлов журналов и промежуточных вычислений. Путь к данным определяется от корня проекта. Параметры, обозначающие локальные архивы, лучше передавать абсолютными путями.

~~~powershell
$py = ".\.venv\Scripts\python.exe"
& $py -m research.urfd_download --help
& $py -m research.external_download inspect --offline
~~~

Команды ниже выполняют **разные опыты**. Параметры действующего детектора в [src/runtime.json](../src/runtime.json) и регрессия в models/temporal_active.npz не переобучаются при установке и запуске окна.

## Цветные ряды URFD

Загрузчик обращается к [серверу Жешувского университета](https://fenix.ur.edu.pl/mkepski/ds/uf.html). Для четырёх кнопок «Диагностики» используйте команды из руководства. Для всех 70 последовательностей выполните

~~~powershell
& $py -m research.urfd_download --all
& $py -m research.urfd_download --all --offline
~~~

При ручном импорте в input/video/URFD/raw нужны архивы вида fall-12-cam0-rgb.zip, в annotations — соответствующие таблицы вида fall-12-data.csv, urfall-cam0-falls.csv и urfall-cam0-adls.csv. Ключ --offline запрещает сетевую загрузку. Можно проверить только перечисленные ряды через --sequence. Распакованные PNG находятся в processed, журналы сверки и SHA-256 в evidence/acquisition. Расчёт времени для PNG использует индексы из таблиц синхронизации, а для MP4 — метки показа файла. Кадры без надёжной метки времени не включаются в расчёт.

Детектор для исходного сравнения использует MediaPipe Lite. Это отдельная модель, которой нет после стандартного setup.cmd. Её проверка, получение и запуск исходного расчёта выполняются так

~~~powershell
& $py src/model.py --name lite
& $py -m research.evaluate --split all
~~~

В evidence/runs/results.csv появится разбиение URFD на 20 рядов разработки и 50 контрольных. Первые десять последовательностей каждого класса входят в разработку. Результат evaluate характеризует исходный метод. Метрики действующей конфигурации нельзя получить, просто переименовав этот результат.

## Другие источники

Потребуются свободное место и разрешённый доступ к исходным данным. Размеры полных архивов различаются. Для UE4 это примерно 58,5 ГБ, OF-Synthetic — 9,7 ГБ, Le2i — 9,6 ГБ, CAUCAFall — 8,3 ГБ. На распаковку и кэш нужен дополнительный объём. Сценарии выборочной загрузки зависят от поддержки диапазонов сервером. В случае изменения исходного архива сверка может завершиться ошибкой.

| Сценарий | Вход и выход |
|---|---|
| [external_download.py](external_download.py), [external_pilot.py](external_pilot.py) | Изображения UE4 помещаются в data_external/UE4, видео и разметка OF-Synthetic — в data_external/OmniFall. Для чтения полной обучающей части OF-Synthetic укажите --full --extract-train. |
| [external.py](external.py) | Проверяет пилотную выборку и создаёт evidence/external/pilot.csv для 40 рядов UE4 и 40 OF-Synthetic. |
| [expand.py](expand.py), [expand_real.py](expand_real.py), [expand_avi.py](expand_avi.py) | Подготовка 200 рядов UE4 и трёх частей Le2i. Исходные AVI Le2i находятся в data_external/Le2i. Таблицы разбиения по людям и исключённых повторов находятся в evidence/v4/datasets. |
| [external_real.py](external_real.py) | Проверка 19 записей CAUCAFall и их разметки. Локальный ZIP можно поместить в data_external/CAUCAFall/Dataset CAUCAFall.zip. Список для проверки — evidence/external/cauca_test.csv. |

Для загрузки и сверки подготовленных источников предусмотрены следующие команды. Внешние архивы не помещайте в систему контроля версий.

~~~powershell
& $py -m research.external_download ue4
& $py -m research.external_download omni --full --extract-train
& $py -m research.external
& $py -m research.expand ue4
& $py -m research.expand le2i --part train
& $py -m research.expand le2i --part val
& $py -m research.expand le2i --part test
& $py -m research.external_real
& $py -m research.expand_audit ue4
& $py -m research.expand_audit le2i
& $py -m research.expand_audit summary
~~~

Для своего архива вместо загрузки укажите --archive и путь к исходному ZIP или TAR в соответствующей команде получения данных. Аннотации при этом могут потребовать отдельного скачивания. Без сети заранее подготовьте кэш в каталогах источников и передайте --offline тем командам, которые поддерживают этот ключ. Точные ссылки и контрольные суммы метаданных приведены в сценариях получения.

## Сравнение правил и классических классификаторов

Этот эксперимент использует 20 рядов URFD и пилотные выборки. Нужны результаты предыдущих этапов, MediaPipe Full и scikit-learn с поддержкой параметра alpha в LogisticRegression. В отдельной исследовательской среде использовался scikit-learn 1.10.0. Для проверки на CAUCAFall дополнительно требуется Lite.

~~~powershell
& $py -m pip install scikit-learn==1.10.0
& $py -m research.extract_features --model full --part dev
& $py -m research.extract_features --model full --part external
& $py -m research.study
& $py -m research.verify_study
~~~

Сценарий study заново подбирает параметры в рамках этого опыта. Он обновляет [selection.json](selection.json) в research и сохраняет протокол в evidence/v3. Повторять обучение для запуска приложения не нужно. Сценарий verify_study использует отдельный [путь обработки для выбранных правил](rule_pipeline.py) и сверяет файлы по frozen.json. Сверка останавливается при несовпадении состава или хешей. Не подменяйте хеши в протоколах прежних запусков.

## Временные признаки и контрольная оценка

[prepare_poses.py](prepare_poses.py) готовит массивы поз в evidence/v4/cache. Эта ветвь рассчитана на NVIDIA CUDA, совместимую сборку PyTorch, ONNX, psutil и утилиту nvidia-smi. Она не используется для работы приложения на ЦП. Пример после подготовки Le2i и отдельной установки исследовательских зависимостей

~~~powershell
& $py -m research.prepare_poses --part train --limit 1
& $py -m research.holdout --part val
~~~

Для защищённой от изменений оценки тестовых частей сценарий holdout дополнительно требует исходный протокол evidence/v4/selected.json и файлы именно с указанными в нём контрольными суммами. Полный эксперимент отбора 144 временных моделей, архив его промежуточных весов и исторические протоколы не входят в чистый клон. Этот сценарий не заменяет обучение модели.

Для повторного измерения работы готового детектора используйте один и тот же [pipeline.process](../src/pipeline.py) с параметром visual=False. Для URFD подавайте кадры media.pngs по 50 именам из контрольной части evaluate.partition(), для Le2i и CAUCAFall используйте media.video по путям из expand.test() и external_real.pilot(). В каждой записи учитывайте только события alert. Отдельные предупреждения low не являются обнаружениями падений. Функции holdout.result и holdout.statistics сопоставляют сигналы с разметкой и агрегируют показатели. Воспроизведение по известному разбиению не даёт независимой оценки на новых людях.
