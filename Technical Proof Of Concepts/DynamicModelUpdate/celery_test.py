import redis
from celery import Celery
import os
import time

from scipy.cluster.hierarchy import average

broker =  "redis://127.0.0.1:6379/0"
backend = "redis://127.0.0.1:6379/1"
app = Celery(broker= broker, backend=backend)

lst = [1,2,3,4,5]

@app.task(name='fn1')
def fn1(lst):
    return ({'function': 'fn1', 'result': min(lst)})

@app.task(name='fn2')
def fn2(lst):
    return ({'function': 'fn2', 'result': max(lst)})

def main():
    res1 = fn1.delay(lst)
    res2 = fn2.delay(lst)

    # for i in ([res1]):
    #     print(i.get()['function'], i.get()['result'])
    while not res1 and not res2:
        time.sleep(1)
    print(res1.get(), res2.get())


if __name__ == "__main__":
    main()
