"""Regenerate two synthetic timing signals. No spoken interview or ASR is used."""
from pathlib import Path
import math
import wave

for number in (1,2):
    with wave.open(str(Path(__file__).parent / f"C0{number}.wav"),"wb") as file:
        file.setparams((1,1,8000,0,"NONE","NONE"))
        file.writeframes(bytes(128+int(12*math.sin(i*math.pi*(300+number*50)/4000))
                              if i%16000<1600 else 128 for i in range(80000)))
