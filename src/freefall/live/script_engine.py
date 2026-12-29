"""Evaluate small, pure data scripts. Python syntax, no host interpreter or object access."""
import ast
import math
import operator
import time


class ScriptError(ValueError):
    """Fixed error codes only. A diagnostic must never echo script input."""


BINARY = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
          ast.Div: operator.truediv, ast.FloorDiv: operator.floordiv, ast.Mod: operator.mod}
COMPARE = {ast.Eq: operator.eq, ast.NotEq: operator.ne, ast.Lt: operator.lt,
           ast.Gt: operator.gt, ast.LtE: operator.le, ast.GtE: operator.ge,
           ast.In: lambda a, b: a in b, ast.NotIn: lambda a, b: a not in b}
FUNCTIONS = {"sum": sum, "min": min, "max": max, "abs": abs, "round": round,
             "sorted": sorted, "len": len, "float": float, "int": int,
             "str": str, "bool": bool, "range": range, "list": list,
             "all": all, "any": any, "enumerate": lambda x: list(enumerate(x))}
STRING_OPS = {"strip": str.strip, "lower": str.lower, "upper": str.upper,
              "startswith": str.startswith, "endswith": str.endswith,
              "split": str.split, "splitlines": str.splitlines, "count": str.count}
HELP = ("run_script evaluates bounded Python locally. path=@inline and text=source, "
        "or path=one text input file and text=source using data, or path=an existing .py alone. "
        "Use assignments, for, if, lists, dicts, comprehensions, arithmetic, splitlines, split, "
        "range, len, sorted, sum, min, max, round and print. No imports, shell or I/O. "
        "Create requested files separately using create_file. ")


def require(condition, reason="unsupported"):
    if not condition:
        raise ScriptError(reason)


def measure(value, depth=0):
    require(depth <= 6, "size")
    if type(value) is str:
        require(len(value) <= 32768, "size")
        return 1 + len(value)
    if type(value) is float:
        require(math.isfinite(value), "number")
    elif type(value) is int:
        require(value.bit_length() <= 256, "number")
    elif type(value) in (list, tuple, dict):
        require(len(value) <= 4096, "size")
        elements = value.items() if type(value) is dict else value
        size = 1
        for item in elements:
            size += measure(item, depth+1)
            require(size <= 65536, "size")
        return size
    elif type(value) is range:
        require(len(value) <= 4096, "size")
    else:
        require(value is None or type(value) is bool)
    return 8


class Machine:
    def __init__(self, data, valid):
        self.names = {"data": data}
        self.valid = valid
        self.deadline = time.monotonic() + 1.0
        self.fuel = 60000
        self.space = 2_000_000
        self.output = []
        self.length = 0

    def check(self):
        self.fuel -= 1
        require(self.fuel > 0 and time.monotonic() <= self.deadline, "limit")
        if self.fuel % 64 == 0:
            require(self.valid(), "cancelled")

    def bind(self, target, value):
        if isinstance(target, ast.Name):
            require(not target.id.startswith("_") and target.id not in FUNCTIONS and target.id != "print")
            self.names[target.id] = value
        elif isinstance(target, ast.Subscript) and isinstance(target.value, ast.Name):
            # Frequency tables contain only primitive values, never references
            # back into the container or nested mutable objects.
            table = self.value(target.value)
            key = self.value(target.slice)
            require(type(table) is dict and type(key) in (str, int))
            require(type(value) in (int, float, bool, str))
            table[key] = value
            self.space -= measure(table)
            require(self.space >= 0, "size")
        elif isinstance(target, (ast.Tuple, ast.List)):
            require(type(value) in (tuple, list) and len(target.elts) == len(value))
            for key, item in zip(target.elts, value):
                self.bind(key, item)
        else:
            raise ScriptError("unsupported")

    def binary(self, op, a, b):
        fn = BINARY.get(type(op))
        require(fn is not None)
        if isinstance(op, ast.Add) and type(a) is type(b) and type(a) in (list, tuple, str):
            return fn(a, b)
        require(type(a) in (int, float) and type(b) in (int, float))
        return fn(a, b)

    def value(self, node):
        self.check()
        value = self.evaluate(node)
        self.space -= measure(value)
        require(self.space >= 0, "size")
        return value

    def evaluate(self, n):
        get = self.value
        if isinstance(n, ast.Constant):
            return n.value
        if isinstance(n, ast.Name):
            return self.names[n.id]
        if isinstance(n, (ast.List, ast.Tuple)):
            items = [get(i) for i in n.elts]
            return tuple(items) if isinstance(n, ast.Tuple) else items
        if isinstance(n, ast.Dict):
            return {get(k):get(v) for k,v in zip(n.keys, n.values)}
        if isinstance(n, ast.Subscript):
            return get(n.value)[get(n.slice)]
        if isinstance(n, ast.BinOp):
            return self.binary(n.op, get(n.left), get(n.right))
        if isinstance(n, ast.UnaryOp):
            return {ast.USub:operator.neg, ast.UAdd:operator.pos, ast.Not:operator.not_}[type(n.op)](get(n.operand))
        if isinstance(n, ast.BoolOp):
            for item in n.values:
                v = get(item)
                if bool(v) == isinstance(n.op, ast.Or):
                    break
            return v
        if isinstance(n, ast.Compare):
            a = get(n.left)
            for op, right in zip(n.ops, n.comparators):
                b = get(right)
                if not COMPARE[type(op)](a,b):
                    return False
                a = b
            return True
        if isinstance(n, ast.IfExp):
            return get(n.body if get(n.test) else n.orelse)
        if isinstance(n, (ast.ListComp, ast.GeneratorExp)):
            require(len(n.generators) == 1 and not n.generators[0].is_async)
            loop, outer, rows = n.generators[0], self.names, []
            self.names = self.names.copy()
            for item in get(loop.iter):
                self.check()
                self.bind(loop.target, item)
                if all(get(p) for p in loop.ifs):
                    rows.append(get(n.elt))
            self.names = outer
            return rows
        if isinstance(n, ast.Call):
            require(not n.keywords)
            args = [get(arg) for arg in n.args]
            if isinstance(n.func, ast.Name):
                fn = FUNCTIONS[n.func.id]
                if fn is round and len(args) == 2:
                    require(type(args[1]) is int and abs(args[1]) <= 100, "number")
                return fn(*args)
            if isinstance(n.func, ast.Attribute):
                obj = get(n.func.value)
                if type(obj) is str and n.func.attr in STRING_OPS:
                    return STRING_OPS[n.func.attr](obj, *args)
                if type(obj) is dict and n.func.attr == "get":
                    return obj.get(*args)
        raise ScriptError("unsupported")

    def block(self, statements):
        for n in statements:
            self.check()
            if isinstance(n, ast.Assign) and len(n.targets) == 1:
                self.bind(n.targets[0], self.value(n.value))
            elif isinstance(n, ast.AugAssign) and isinstance(n.target, ast.Name):
                value = self.binary(n.op, self.value(n.target), self.value(n.value))
                self.space -= measure(value)
                require(self.space >= 0, "size")
                self.bind(n.target, value)
            elif isinstance(n, ast.If):
                self.block(n.body if self.value(n.test) else n.orelse)
            elif isinstance(n, ast.For) and not n.orelse:
                for item in self.value(n.iter):
                    self.check()
                    self.bind(n.target, item)
                    self.block(n.body)
            elif (isinstance(n, ast.Expr) and isinstance(n.value, ast.Call)
                  and isinstance(n.value.func, ast.Name) and n.value.func.id == "print"
                  and not n.value.keywords):
                line = " ".join(str(self.value(arg)) for arg in n.value.args)
                self.length += len(line)+1
                require(self.length <= 2000, "output")
                self.output.append(line)
            else:
                raise ScriptError("unsupported")


def execute(source, data, valid):
    """Only inert values enter and text leaves. No partial output after an error or Stop."""
    require(valid(), "cancelled")
    require(type(source) is str and 0 < len(source) <= 2400 and type(data) is str and len(data) <= 32768, "size")
    try:
        tree = ast.parse(source, mode="exec")
        require(sum(1 for _ in ast.walk(tree)) <= 512, "size")
        machine = Machine(data, valid)
        machine.block(tree.body)
        require(machine.output, "missing_print")
        result = "\n".join(machine.output)
        require(valid(), "cancelled")
        require(all(c.isprintable() or c in "\t\n" for c in result))
        return result
    except ScriptError:
        raise
    except (SyntaxError, ArithmeticError, TypeError, ValueError, LookupError, RecursionError):
        raise ScriptError("invalid") from None
