# 24. Проверка «Кузи» и перенос на «Вася»

18 декабря 2026 года. Для фильтра перед ASR обе модели пропускают слишком много обращений. На сервер и приставку их не ставили.

В [репозитории splastunov](https://github.com/splastunov/microwakeword-ru-model-train/tree/78d0573082f72dfe896715f46374b2ce8bb979fc), истории и четырёх релизах не нашли кода обучения. У `Kuza.tflite` из main вход float32 [1, 16, 96]. Для потокового microWakeWord взяли [релиз 04-a](https://github.com/splastunov/microwakeword-ru-model-train/releases/tag/04-a) с входом int8 [1, 3, 40].

| Модель | Пропуски Piper из 24 | Пропуски Silero из 30 | Ложные Silero из 8 | Ложные Golos из 40 | Из 858 | Из 863 |
|---|---:|---:|---:|---:|---:|---:|
| Кузя 04-a | 23 | - | - | 0 | 23 | 25 |
| Вася, замена последнего слоя | 19 | 28 | 1 | 0 | 8 | 9 |

Три прогона [стенда](../../../server/bench/mww_eval.py) дали одинаковые счётчики. На каждый набор один непрерывный поток, 2 с тишины в начале, 700 мс после записи. Порог 0,85 из релиза, среднее 5 оценок с шагом 30 мс. Максимум одно срабатывание на WAV с паузой. Реакций на начальную тишину не было. На 858 записях медиана времени CPU составила 7,026 с и 8,153 с соответственно, максимум RSS процесса 67 828 и 67 276 КиБ. Параллельно шли другие замеры на ПК Intel Core i7-1355U. Для инференса выделен один поток.

[Проверка Piper](../../../server/bench/oleg24.py) использует 6 шаблонов на каждое имя и 4 голоса. Для «Васи» эти же голоса участвовали в обучении. [Silero и Golos](24-mww-2026-12-18.md) взяты из исходной проверки «Васи». 858 записей получены из 863 исключением пяти упоминаний «Алисы». Наборы пересекаются, числа ошибок складывать нельзя. При сверке SHA-256 PCM совпадений с локальным обучением не нашли. Состав обучения исходного «Кузи» неизвестен. Живых обращений из комнаты в проверке нет.

## Локальный перенос и повтор

[Скрипт](../../../server/bench/ru_model24.py) извлекает 1088 признаков замороженной сети и обучает логистическую регрессию на 640 обращениях и 320 других фразах Piper плюс 1000 фоновых записей Golos из `train.jsonl`. За четыре итерации уточняет положение имени в записи. В копии TFLite изменены только веса последнего слоя, смещение и два масштаба квантования. Оба файла по 60 896 байт. SHA-256 исходника `f141a17fd08a66d0898ce120f9f0c836b37dd6b411f085b327ac1dea52ae3758`, копии `93e26b957614b7ca191d7544dca77e9116cf209a0acf629c949edf6f03ad1821`.

Python 3.11, LiteRT 2.5.0, pymicro-features 2.0.2, NumPy 2.2.6, SciPy 1.17.1, scikit-learn 1.9.1. Запуск из корня с сохранёнными локальными моделями, окружениями и WAV. Для стенда рядом с TFLite релиза создана ссылка с тем же именем и расширением `.json` на `Kuza_microwakeword.json`.

```sh
D="$PWD/server/bench/.local-asr"
R="$D/ru-model"
M="$D/mww"
O="$D/oleg-models/control"
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 PYTHONPATH="$M"
export TF_ENABLE_ONEDNN_OPTS=0 TF_NUM_INTRAOP_THREADS=3 TF_NUM_INTEROP_THREADS=1
"$D/mww-training/.venv/bin/python" -B server/bench/ru_model24.py
for i in 1 2 3
do
    "$M/.venv/bin/python" -B server/bench/mww_eval.py "$R/release/Kuza_microwakeword_finetune_sp_lp.tflite" \
        "$O/kuzya.jsonl" "$O/golos40.jsonl" "$O/eval.jsonl" "$M/control/eval.jsonl"
    "$M/.venv/bin/python" -B server/bench/mww_eval.py "$R/vasya.tflite" \
        "$M/control/silero.jsonl" "$M/control/golos40.jsonl" "$M/control/eval.jsonl" \
        "$O/vasya.jsonl" "$O/eval.jsonl"
done
```
