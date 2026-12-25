"""Консервативная проверка геометрии проекции. Не требует видимости лица или ног."""
import math
import numpy as np
from motion import measure

CHAINS=((11,13,15),(12,14,16),(23,25,27,29,31),(24,26,28,30,32))
def distance(a,i,j):
    return math.hypot(float(a[i,0]-a[j,0]),float(a[i,1]-a[j,1]))


def reliable(a,*,acquiring=True):
    s=measure(0,a)
    if s is None:return a,'',()
    L=s.pose.length
    shoulder=distance(a,11,12)
    hips=distance(a,23,24)
    # При сильном ракурсном сокращении оси наклон становится ненадёжен.
    # Не используем это наблюдение как начало движения или низкой позы.
    if acquiring and ((shoulder>4.5*L and hips>2.2*L) or (
            s.pose.angle>110 and shoulder>2.25*L and hips>1.3*L)):
        return np.zeros_like(a),'неустойчивая ось корпуса',tuple(range(33))
    invalid=set()
    scale=max(L,shoulder,hips)
    for chain in CHAINS:
        for index,(i,j) in enumerate(zip(chain,chain[1:])):
            if a[i,2]<.25 or a[j,2]<.25 or distance(a,i,j)>scale*(1.9 if index<2 else 1.15):
                invalid.update(chain[index+1:])
                break
    if not invalid:return a,'',()
    result=a.copy()
    result[list(invalid)]=0
    return result,'',tuple(sorted(invalid))

