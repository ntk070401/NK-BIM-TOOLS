# -*- coding: utf-8 -*-
"""Check every tool script for syntax errors and Revit version problems.

Run with IronPython 2.7, the engine these tools are written for:

    ipy check_tools.py <repo folder> <API folder> [<API folder> ...]

Each API folder is named after a Revit version (for example 2026) and holds
the RevitAPI.dll and RevitAPIUI.dll reference assemblies of that version.
Only their metadata is read. No Revit code is executed.

What is reported:
  - syntax errors
  - Revit types and members that do not exist in every given version,
    unless the code handles the difference with one of:
      * try/except AttributeError where the other branch uses a member that
        exists in the missing versions, as id_key() does
      * an "if" that tests hasattr() for that member, or the Revit version

The type of a variable is not known here, so members of variables are compared
by name only. When a report is wrong, add "# api-ok" at the end of that line.
"""
import ast
import os
import subprocess
import sys

import clr

clr.AddReference("System.Reflection.Metadata")
clr.AddReference("IronPython")
clr.AddReference("Microsoft.Scripting")
from IronPython.Hosting import Python
from Microsoft.Scripting import SourceCodeKind
from System.IO import Directory, File, SearchOption
from System.Reflection import FieldAttributes, MethodAttributes, TypeAttributes
from System.Reflection.Metadata import (
    HandleKind, PEReaderExtensions, TypeDefinitionHandle, TypeReferenceHandle
)
from System.Reflection.PortableExecutable import PEReader
from System.Text import Encoding

ENGINE = Python.CreateEngine()

API_FILES = ("RevitAPI.dll", "RevitAPIUI.dll")
API_ROOT = "Autodesk.Revit"
IGNORE_MARK = "# api-ok"

# Removed from ElementId in Revit 2026. A comparison by name cannot see this,
# because WorksetId and ScheduleFieldId still have the same member.
REMOVED_BY_HAND = {"IntegerValue": ["2026"]}

# Names that .NET and WinForms objects also have, such as ToolTip.SetToolTip.
# On a variable they say nothing about the Revit version.
DOTNET_NAMES = set([
    "CompareTo", "DisplayMode", "Expansion", "Generate", "InstanceId",
    "Paste", "Result", "SetToolTip", "Translate"
])

# "from pyrevit import DB, UI" gives these namespaces.
PYREVIT_NAMES = {"DB": "Autodesk.Revit.DB", "UI": "Autodesk.Revit.UI"}

# Members that every .NET object or enum has.
OBJECT_MEMBERS = set([
    "Equals", "GetHashCode", "GetType", "ReferenceEquals", "ToString",
    "Overloads"
])
ENUM_MEMBERS = set([
    "CompareTo", "Format", "GetName", "GetNames", "GetTypeCode",
    "GetUnderlyingType", "GetValues", "HasFlag", "IsDefined", "Parse",
    "ToObject", "TryParse", "value__"
])

MISSING_MEMBER_ERRORS = set([
    "AttributeError", "StandardError", "Exception", "BaseException"
])
VERSION_WORDS = ("version", "is_newer_than", "is_older_than", "is_exactly")


# ------------------------------------------------------------- Revit API index
class Api(object):
    """Public types and members of one Revit version."""

    def __init__(self, folder):
        self.version = os.path.basename(os.path.normpath(folder))
        self.types = {}         # full type name -> own public member names
        self.bases = {}         # full type name -> full base type name
        self.namespaces = set()
        self.names = set()      # every public member name
        for name in API_FILES:
            self._read(os.path.join(folder, name))

    def _read(self, path):
        pe = PEReader(File.OpenRead(path))
        try:
            reader = PEReaderExtensions.GetMetadataReader(pe)
            for handle in reader.TypeDefinitions:
                self._add_type(reader, reader.GetTypeDefinition(handle))
        finally:
            pe.Dispose()

    def _add_type(self, reader, definition):
        full_name = public_type_name(reader, definition)
        if full_name is None or not full_name.startswith(API_ROOT):
            return

        members = set()
        for handle in definition.GetFields():
            field = reader.GetFieldDefinition(handle)
            access = field.Attributes & FieldAttributes.FieldAccessMask
            if access == FieldAttributes.Public:
                members.add(reader.GetString(field.Name))
        for handle in definition.GetMethods():
            method = reader.GetMethodDefinition(handle)
            access = method.Attributes & MethodAttributes.MemberAccessMask
            if access == MethodAttributes.Public:
                name = reader.GetString(method.Name)
                members.add(name)
                for prefix in ("get_", "set_", "add_", "remove_"):
                    if name.startswith(prefix):
                        members.add(name[len(prefix):])

        self.types[full_name] = members
        self.bases[full_name] = base_type_name(reader, definition)
        self.names.update(members)
        if definition.GetDeclaringType().IsNil:
            parts = full_name.split(".")[:-1]
            for count in range(1, len(parts) + 1):
                self.namespaces.add(".".join(parts[:count]))

    def has(self, full_name):
        return full_name in self.types or full_name in self.namespaces

    def type_has_member(self, type_name, member):
        if type_name in self.namespaces:
            return False
        while type_name in self.types:
            if member in self.types[type_name]:
                return True
            type_name = self.bases[type_name]
        if type_name == "System.Enum":
            return member in ENUM_MEMBERS or member in OBJECT_MEMBERS
        if type_name in ("System.Object", "System.ValueType", None):
            return member in OBJECT_MEMBERS
        return True             # inherits from a type outside the Revit API


def public_type_name(reader, definition):
    """Full name of a public type (nested types as Outer.Inner), else None."""
    visibility = definition.Attributes & TypeAttributes.VisibilityMask
    name = reader.GetString(definition.Name)
    if visibility == TypeAttributes.Public:
        return reader.GetString(definition.Namespace) + "." + name
    if visibility == TypeAttributes.NestedPublic:
        outer = reader.GetTypeDefinition(definition.GetDeclaringType())
        outer_name = public_type_name(reader, outer)
        return outer_name and outer_name + "." + name
    return None


def base_type_name(reader, definition):
    handle = definition.BaseType
    if handle.IsNil:
        return None
    if handle.Kind == HandleKind.TypeDefinition:
        base = reader.GetTypeDefinition(
            clr.Convert(handle, TypeDefinitionHandle))
        return public_type_name(reader, base) or "(not public)"
    if handle.Kind == HandleKind.TypeReference:
        base = reader.GetTypeReference(
            clr.Convert(handle, TypeReferenceHandle))
        return "{0}.{1}".format(
            reader.GetString(base.Namespace), reader.GetString(base.Name))
    return "(generic)"


# -------------------------------------------------------------- script checker
class ScriptChecker(ast.NodeVisitor):
    """Collect Revit names in one script that are missing in some version."""

    def __init__(self, apis):
        self.apis = apis
        self.aliases = {}       # name in the script -> full Revit name
        self.star_imports = []  # namespaces imported with *
        self.guards = []        # enclosing try and if statements
        self.problems = {}      # (line, name) -> versions

    # imports
    def visit_Import(self, node):
        for item in node.names:
            if item.name.split(".")[0] != "Autodesk":
                continue
            if self._check_full_name(node, item.name):
                if item.asname:
                    self.aliases[item.asname] = item.name
                else:
                    self.aliases["Autodesk"] = "Autodesk"

    def visit_ImportFrom(self, node):
        module = node.module or ""
        for item in node.names:
            local_name = item.asname or item.name
            if module == "pyrevit" and item.name in PYREVIT_NAMES:
                self.aliases[local_name] = PYREVIT_NAMES[item.name]
            elif module.split(".")[0] == "Autodesk":
                if item.name == "*":
                    if self._check_full_name(node, module):
                        self.star_imports.append(module)
                    continue
                full_name = module + "." + item.name
                if self._check_full_name(node, full_name):
                    self.aliases[local_name] = full_name

    def _check_full_name(self, node, full_name):
        """Report a missing type or namespace. True when it is in the API."""
        missing = [a.version for a in self.apis if not a.has(full_name)]
        if missing and not any(
                kind == "try" and errors & set(["ImportError", "Exception"])
                for kind, errors, _ in self.guards):
            self._report(node, full_name, missing)
        return not missing

    # names
    def _resolve(self, node):
        """Full Revit name of an expression such as DB.Wall, else None."""
        if isinstance(node, ast.Name):
            if node.id in self.aliases:
                return self.aliases[node.id]
            for namespace in self.star_imports:
                full_name = namespace + "." + node.id
                if any(full_name in a.types for a in self.apis):
                    return full_name
        elif isinstance(node, ast.Attribute):
            owner = self._resolve(node.value)
            if owner is not None:
                full_name = owner + "." + node.attr
                if any(a.has(full_name) for a in self.apis):
                    return full_name
        return None

    def visit_Name(self, node):
        full_name = self._resolve(node)
        if full_name is not None and isinstance(node.ctx, ast.Load):
            self._check(node, full_name, node.id, [
                a.version for a in self.apis if not a.has(full_name)])

    def visit_Attribute(self, node):
        owner = self._resolve(node.value)
        if owner is None:
            missing = self._versions_without(node.attr)
            label = "." + node.attr
        else:
            # Where the owner itself is missing, only the owner is reported.
            full_name = owner + "." + node.attr
            missing = [
                a.version for a in self.apis
                if a.has(owner) and not a.has(full_name)
                and not a.type_has_member(owner, node.attr)
            ]
            label = full_name
        if not node.attr.startswith("__"):
            self._check(node, label, node.attr, missing)
        self.visit(node.value)

    def _versions_without(self, name):
        """Versions that lack a member name which other versions have."""
        if name in REMOVED_BY_HAND:
            return REMOVED_BY_HAND[name]
        # Very short names are mostly from .NET, such as Color.B.
        if name in DOTNET_NAMES or len(name) < 3:
            return []
        missing = [a.version for a in self.apis if name not in a.names]
        if len(missing) == len(self.apis):
            return []           # not a Revit name
        return missing

    # version guards
    def visit_TryExcept(self, node):
        errors = set()
        for handler in node.handlers:
            if handler.type is None:
                errors.add("Exception")
            else:
                errors.update(names_in(handler.type))
        self._visit_guarded(node.body, "try", errors, node.handlers)
        self._visit_guarded(node.handlers, "except", errors, node.body)
        for child in node.orelse:
            self.visit(child)

    def _visit_guarded(self, nodes, kind, details, other_branch):
        self.guards.append((kind, details, other_branch))
        for node in nodes:
            self.visit(node)
        self.guards.pop()

    def visit_If(self, node):
        self.visit(node.test)
        self._visit_guarded(node.body + node.orelse, "if", node.test, None)

    def visit_IfExp(self, node):
        self.visit(node.test)
        self._visit_guarded([node.body, node.orelse], "if", node.test, None)

    def _is_guarded(self, name, missing):
        for kind, details, other_branch in self.guards:
            if kind == "if":
                if tests_version(details, name):
                    return True
            elif details & MISSING_MEMBER_ERRORS:
                others = names_in(*other_branch) - set([name])
                if any(self._works_in(other, missing) for other in others):
                    return True
        return False

    def _works_in(self, name, versions):
        return name not in REMOVED_BY_HAND and all(
            name in a.names for a in self.apis if a.version in versions)

    # results
    def _check(self, node, label, name, missing):
        if missing and not self._is_guarded(name, missing):
            self._report(node, label, missing)

    def _report(self, node, label, missing):
        self.problems[(node.lineno, label)] = missing


def names_in(*nodes):
    """Every variable and attribute name used below the given nodes."""
    names = set()
    for root in nodes:
        for node in ast.walk(root):
            if isinstance(node, ast.Name):
                names.add(node.id)
            elif isinstance(node, ast.Attribute):
                names.add(node.attr)
    return names


def tests_version(test, name):
    """True when an "if" test checks the Revit version or hasattr(name)."""
    names = names_in(test)
    if any(word in n.lower() for n in names for word in VERSION_WORDS):
        return True
    return "hasattr" in names and any(
        isinstance(n, ast.Str) and n.s == name for n in ast.walk(test))


# --------------------------------------------------------------------- running
def report(level, path, line, message):
    """Print a message that GitHub also shows on the changed line."""
    print("{0}:{1}: {2}".format(path, line, message))
    if os.environ.get("GITHUB_ACTIONS"):
        safe_path = path.replace("%", "%25").replace(
            ",", "%2C").replace(":", "%3A")
        print("::{0} file={1},line={2}::{3}".format(
            level, safe_path, line, message.replace("%", "%25")))


def check_file(repo, path, apis):
    """Check one script and return the number of errors."""
    full_path = os.path.join(repo, path)
    with open(full_path, "rb") as stream:
        source = stream.read()
    lines = source.splitlines()

    if lines and lines[0].startswith("#!") and "python3" in lines[0]:
        report("warning", path, 1,
               "CPython script: only the syntax is checked, not the Revit API")
        code = "import ast, sys; ast.parse(open(sys.argv[1], 'rb').read())"
        if subprocess.call(["python3", "-c", code, full_path]) != 0:
            report("error", path, 1, "Python 3 syntax error, see the log")
            return 1
        return 0

    try:
        # Load the file the way pyRevit does. This also catches non-ASCII text
        # in a script without a "coding" line.
        ENGINE.CreateScriptSourceFromFile(
            full_path, Encoding.UTF8, SourceCodeKind.File).Compile()
        tree = ast.parse(source, path)
    except SyntaxError as error:
        report("error", path, error.lineno or 1,
               "Syntax error: {0}".format(error.msg))
        return 1

    checker = ScriptChecker(apis)
    checker.visit(tree)
    count = 0
    for (line, label), missing in sorted(checker.problems.items()):
        if IGNORE_MARK in lines[line - 1]:
            continue
        count += 1
        report("error", path, line, "{0} does not exist in Revit {1}".format(
            label, ", ".join(missing)))
    return count


def find_scripts(repo):
    """Relative paths of all scripts, without hidden folders such as .github."""
    # os.walk does not see folders in IronPython 2.7 on Linux.
    for full_path in sorted(Directory.GetFiles(
            repo, "*.py", SearchOption.AllDirectories)):
        path = os.path.relpath(full_path, repo)
        if not any(part.startswith(".") for part in path.split(os.sep)):
            yield path


def main():
    if len(sys.argv) < 3:
        print(__doc__)
        return 2
    repo = sys.argv[1]
    apis = [Api(folder) for folder in sys.argv[2:]]
    scripts = list(find_scripts(repo))
    if not scripts:
        print("No scripts found in " + repo)
        return 2
    errors = sum([check_file(repo, path, apis) for path in scripts])
    print("{0} scripts checked against Revit {1}: {2} errors".format(
        len(scripts), ", ".join(a.version for a in apis), errors))
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
