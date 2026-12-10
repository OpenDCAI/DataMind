"""Graph-only specialization of DataMind's typed tool catalogue."""
from dataclasses import dataclass,field
from typing import Any,Callable
from .contracts import DataSurface,ToolAccess

@dataclass(frozen=True)
class ToolSpec:
    name:str
    description:str
    input_schema:dict
    handler:Callable
    metadata:dict=field(default_factory=lambda:{'surface':'graph','access':'read'})
    @property
    def access(self):return ToolAccess(self.metadata['access'])
    @property
    def surface(self):return DataSurface.GRAPH

class ToolRegistry:
    def __init__(self):self._tools={}
    def add(self,spec):
        if spec.name in self._tools:raise ValueError('Tool collision: '+spec.name)
        self._tools[spec.name]=spec
    def get(self,name):
        if name not in self._tools:raise ValueError('Unknown Graph tool: '+name)
        return self._tools[name]
    def names(self):return sorted(self._tools)
