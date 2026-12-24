"""Open Interpreter App Server 흉내: 정해진 말에 정해진 순서로 답한다."""
import json
import sys


def out(message):
    sys.stdout.write(json.dumps(message, ensure_ascii=False) + '\n')
    sys.stdout.flush()


def delta(text, item='m1'):
    out({'method': 'item/agentMessage/delta', 'params': {'delta': text, 'itemId': item}})


def finish(status='completed', error=None):
    out({'method': 'turn/completed', 'params': {'turn': {'id': 't', 'status': status, 'error': error}}})


def answer():
    for piece in ('네', ', 파일을', ' 만들', '었습니다', '.'):
        delta(piece)
    delta('두 번째 답', 'm2')
    finish()


for line in sys.stdin:
    message = json.loads(line)
    method, number = message.get('method'), message.get('id')
    if method == 'initialize':
        out({'id': number, 'result': {}})
    elif method == 'thread/start':
        out({'id': number, 'result': {'thread': {'id': 'T1'}}})
    elif method == 'turn/interrupt':
        out({'id': number, 'result': {}})
    elif method == 'turn/start':
        out({'id': number, 'result': {'turn': {'id': 't'}}})
        text = message['params']['input'][0]['text']
        if text == 'approve':
            out({'id': 900, 'method': 'item/commandExecution/requestApproval',
                 'params': {'command': 'dir', 'reason': 'list files'}})
        elif text == 'fail':
            finish('failed', {'message': 'model not found'})
        elif text != 'hold':
            answer()
    elif number == 900:
        delta('결정=' + message['result']['decision'])
        finish()
