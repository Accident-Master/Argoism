"""Total, bounded metrics v1 instruction set. Accepts no Python, file or network operations."""
from fractions import Fraction
from statistics import median
import json
import sys

REDUCE={"mean":lambda x:sum(x)/len(x),"range":lambda x:max(x)-min(x),"min":min,"max":max,
        "sum":sum,"count":lambda x:Fraction(len(x)),"median":median}
COMBINE={"add":lambda a,b:a+b,"subtract":lambda a,b:a-b,"midpoint":lambda a,b:(a+b)/2}


def validate(tool):
    ops=tool if type(tool) is list else [tool]
    if not 1<=len(ops)<=15:
        raise ValueError("统计指令须为 1–15 步")
    depth=0
    for op in ops:
        if type(op) is str and op in REDUCE:
            depth+=1
        elif type(op) is str and op in COMBINE and depth>=2:
            depth-=1
        else:
            raise ValueError("拒绝未知操作或无效操作数")
    if depth!=1:
        raise ValueError("须返回一项列统计量")
    return ops


def evaluate(column,ops):
    stack=[]
    values=list(map(Fraction,column))
    for op in ops:
        if op in REDUCE:
            stack.append(REDUCE[op](values))
        else:
            b=stack.pop()
            stack.append(COMBINE[op](stack.pop(),b))
    return str(stack[0])


if __name__=="__main__":
    request=json.load(sys.stdin)
    ops=validate(request["tool"])
    print(json.dumps({"values":[evaluate(column,ops) for column in request["columns"]]}))
