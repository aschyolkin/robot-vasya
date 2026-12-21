# 24. Обучение и проверка openWakeWord

18 декабря 2026 года. Цель - узнать, можно ли отсеять фоновую речь перед GigaAM v4 и сохранить обращения к Васе. [Сводка результатов](24-comparison.md).

## Варианты

В [openWakeWord 368c037](https://github.com/dscripka/openWakeWord/tree/368c03716d1e92591906a84949bc477f3a834455) среди встроенных моделей нет «Васи». На ПК обучены два локальных классификатора DNN. Оба работают поверх фиксированных моделей мел-спектрограммы и речевых признаков из [релиза v0.5.1](https://github.com/dscripka/openWakeWord/releases/tag/v0.5.1). Модель получает 16 векторов по 96 чисел и выдаёт оценку раз в 80 мс.

- `vasya.onnx` использует те же WAV, что и [третий microWakeWord](24-mww-2026-12-18.md). Взяты 1640 положительных и 1370 отрицательных фрагментов по 1,5 с. Позиция в двухсекундном окне выбирается случайно, остаток заполняется тишиной.
- `context.onnx` использует те же исходные 640 обращений и 320 других фраз Piper и 1000 фоновых записей Golos. В каждом классе есть имя или другое слово на тишине, перед речью и между фрагментами речи. Конец вставки приходится на 1,55-1,94 с окна. Для фоновых примеров в непрерывной последовательности брали окно с шагом 240 мс внутри блоков по 10 с. Получилось 1920 положительных и 12 350 отрицательных окон.
- `Kuza.tflite` из [основной ветки splastunov](https://github.com/splastunov/microwakeword-ru-model-train/tree/78d0573082f72dfe896715f46374b2ce8bb979fc) имеет вход float32 размером 1 × 16 × 96. Его проверили с TFLite-версией признаков openWakeWord. У [другой модели из релиза 04-a](24-ru-model.md) вход int8 размером 1 × 3 × 40. Для неё нужен microWakeWord. Причислять эти файлы к одной модели по имени нельзя.

Параметры обучения зафиксированы в [oww_train.py](../../../server/bench/oww_train.py). Использованы штатные `AudioFeatures`, `Model.train_model` и экспорт в ONNX. Скрытый слой 128, один блок, 800 шагов, 128 примеров каждого класса на шаг, вес отрицательного примера 2, seed 24. Это небольшие опыты с собственными данными. Полный набор фоновых записей из инструкции авторов не скачивали. Два режима подготовки меняют несколько условий одновременно, поэтому разницу нельзя приписать одному из них.

## Среда

Intel Core i7-1355U, Linux x86-64, Python 3.11.15, NumPy 1.26.4, ONNX Runtime 1.32.0, PyTorch 2.7.1+cpu, LiteRT 2.5.0. Обучение на CPU в три потока. Инференс на CPU в один поток без VAD, подавления шума и проверки личности. В локальной копии `openwakeword/train.py` импорт `openwakeword.data` перенесён в блок запуска CLI, чтобы не устанавливать зависимости неиспользуемого генератора данных. Код сети и обучающего цикла не менялся.

Каждый классификатор «Вася» занимает 857 275 байт. Общие модели ONNX занимают ещё 2 414 536 байт. Для контроля можно сверить SHA-256.

| Файл | SHA-256 |
|---|---|
| vasya.onnx | `3fd5a09ea744cdecd36c2c348b5d3bba4131b7b56aa1ed78636568882a7f43b4` |
| context.onnx | `e2ade9469f43a83b2068ea6cb72d1f8a153b8ea3f33c433e2b5568f8130dba94` |
| embedding_model.onnx | `70d164290c1d095d1d4ee149bc5e00543250a7316b59f31d056cff7bd3075c1f` |
| melspectrogram.onnx | `ba2b0e0f8b7b875369a2c89cb13360ff53bac436f2895cced9f479fa65eb176f` |

## Повтор проверки

Локальные модели, контроль, копия исходников и окружения лежат в игнорируемом каталоге `server/bench/.local-asr/`. Запуск из корня проекта. Команда читает готовые файлы и не обращается к сети.

```sh
D="$PWD/server/bench/.local-asr"
O="$D/oww"
C="$D/oleg-models/control"
export PYTHONPATH="$O/src" OPENBLAS_NUM_THREADS=1
for i in 1 2 3; do
    for name in vasya context; do
        "$O/.eval/bin/python" -B server/bench/oww_eval.py "$O/$name.onnx" \
            "$D/mww/control/silero.jsonl" "$C/vasya.jsonl" "$C/golos40.jsonl" "$C/eval.jsonl" \
            --cutoff 0.5 --cutoff 0.8 --cutoff 0.9 --cutoff 0.99
    done
    "$O/.eval/bin/python" -B server/bench/oww_eval.py "$D/ru-model/trainer/Kuza.tflite" \
        "$C/kuzya.jsonl" "$C/golos40.jsonl" "$C/eval.jsonl" --cutoff 0.5 --cutoff 0.85
done
```

[Стенд](../../../server/bench/oww_eval.py) передаёт ровно по 1280 отсчётов, сохраняет остаток между WAV и начинает новый поток для каждого набора. При таком размере кадра [обработчик](https://github.com/dscripka/openWakeWord/blob/368c03716d1e92591906a84949bc477f3a834455/openwakeword/utils.py#L387-L410) читает последние 1760 отсчётов. По умолчанию стенд ограничивает этим размером буфер PCM. Флаг `--stock` оставляет исходные 10 с. На 1800 шагах набора Golos из 40 WAV каждое значение с обоими буферами совпало у `vasya.onnx` и `Kuza.tflite`. Время CPU внутри стенда openWakeWord исключает инициализацию и прогрев. Стенд microWakeWord включает их.

## Повтор обучения

При наличии обучающих WAV, исходников и окружений из опыта. Новые веса пишутся в отдельный временный каталог.

```sh
R="$D/mww-training/pilot"
T="$R/training/output/ru_vasya"
F=$(mktemp -d)
"$O/.venv/bin/python" -B server/bench/oww_train.py features \
    "$R/speech/training/output/ru_vasya" "$F/vasya.npz"
"$O/.venv/bin/python" -B server/bench/oww_train.py features \
    "$T" "$F/context.npz" --background "$D/mww/control/train.jsonl"
for name in vasya context; do
    "$O/.venv/bin/python" -B server/bench/oww_train.py train "$F/$name.npz" "$F/$name.onnx"
done
```
