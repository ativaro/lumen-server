"""Keep the tool session handle; evidence decisions are native and have no DB access."""
import os
from fastapi import HTTPException
from .rust_tools import _run


def backend(task, operation, arguments):
    return _run('memory-learning', dict(parent=os.getpid(), task=str(task['id']),
                generation=task['generation'], device=str(task['tool_device_id']) if task.get('tool_device_id') else None,
                operation=operation, arguments=arguments), mode='memory-learning')


class LearningSession:
    def __init__(self, text, candidates, context, *, solutions=True):
        self._state = self._call(dict(operation='new', context=dict(
            user_message=text, existing=candidates, previous_answer=context or {}),
            solutions=solutions))['state']

    @staticmethod
    def _call(value):
        try:
            return _run('learning-session', dict(value, parent=os.getpid()), mode='learning-session')
        except HTTPException as error:
            raise ValueError('Invalid learning event') from error

    @property
    def calls(self):
        return self._state['calls']

    @property
    def items(self):
        return self._state['items']

    @property
    def accepted(self):
        return self._state['accepted']

    def call(self, name, arguments):
        result = self._call(dict(operation='call', state=self._state, name=name, arguments=arguments))
        self._state = result['state']
        if 'error' in result:
            raise ValueError(result['error'])
        return result['result']
