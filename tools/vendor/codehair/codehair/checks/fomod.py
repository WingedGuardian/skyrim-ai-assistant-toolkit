"""One owner for "which XML file is the package's installer".

Four checks used to answer this question independently, and one of them (`_version_claims` in
content.py) answered it differently: it accepted an `Info.xml` anywhere in the tree. A package with
`fomod/Info.xml` = 1.0.0 and `source/Mod/installer/fomod/Info.xml` = 0.1 then produced a false
version mismatch -- the same class the FOMOD checks were fixed for.

The rule: the installer lives at `<root>/fomod/`. Anything deeper is a build input, is not checked,
and `nested_configs` exists so a check can say so out loud.
"""
from __future__ import annotations

import xml.etree.ElementTree as ET

ROOT = "fomod/"

MODULE_CONFIG = ROOT + "moduleconfig.xml"
INFO = ROOT + "info.xml"


def installer(ctx, name):
    """The installer XML called `name` at <root>/fomod/, or None."""
    for entry in ctx.entries():
        if entry.path.lower() == name:
            return entry
    return None


def parse(ctx, entry):
    """(ElementTree root, error string) for one XML entry, cached by path."""
    def build():
        try:
            return ET.fromstring(ctx.package.read(entry.path)), None
        except ET.ParseError as exc:
            return None, str(exc)

    return ctx.cache("xml:" + entry.path.lower(), build)


def nested_configs(ctx):
    """ModuleConfig.xml files that are NOT the installer: deliberately unchecked, never silent."""
    def build():
        return [e for e in ctx.entries()
                if e.path.lower().endswith("moduleconfig.xml") and e.path.lower() != MODULE_CONFIG]

    return ctx.cache("nested-fomod", build)


# ---------------------------------------------------------------------------------------------
# The installer schema (ModConfig 5.0), as the mod managers enforce it.
#
# Vortex validates ModuleConfig.xml against the published ModConfig5.0.xsd before it shows a
# single page, and fails the whole install with `Sch_InvalidElementContentExpecting (Line N)`.
# MO2 and FOMM are forgiving, so a FOMOD that "works" in MO2 can be dead in Vortex (Missives 2026
# 0.5.7: <conditionFlags> before <description>; a plugin with neither <files> nor <conditionFlags>).
# The content models below are a hand transcription of that schema (stdlib only, no lxml); each is
# a regular expression over the child element names, checked against lxml + the real xsd.
# ---------------------------------------------------------------------------------------------
import re

_DEP_CHILD = r"(?:fileDependency|flagDependency|gameDependency|fommDependency|dependencies|[A-Za-z]+Dependency),"
_MODELS = {
    "config": r"moduleName,(?:moduleImage,)?(?:moduleDependencies,)?(?:requiredInstallFiles,)?"
              r"(?:installSteps,)?(?:conditionalFileInstalls,)?",
    "composite": r"(?:" + _DEP_CHILD + r")+",
    "installSteps": r"(?:installStep,)+",
    "installStep": r"(?:visible,)?optionalFileGroups,",
    "optionalFileGroups": r"(?:group,)+",
    "group": r"plugins,",
    "plugins": r"(?:plugin,)+",
    "plugin": r"description,(?:image,)?(?:files,(?:conditionFlags,)?|conditionFlags,(?:files,)?)typeDescriptor,",
    "typeDescriptor": r"(?:dependencyType,|type,)",
    "dependencyType": r"defaultType,patterns,",
    "patterns@dependencyType": r"(?:pattern,)+",
    "pattern@dependencyType": r"dependencies,type,",
    "patterns@conditionalFileInstalls": r"(?:pattern,)+",
    "pattern@conditionalFileInstalls": r"dependencies,files,",
    "fileList": r"(?:file,|folder,)*",  # the schema allows an empty <files/>
    "conditionalFileInstalls": r"patterns,",
    "conditionFlags": r"(?:flag,)+",
    "empty": r"",
}
_COMPOSITE = {"moduleDependencies", "visible", "dependencies"}
_FILELIST = {"requiredInstallFiles", "files"}
_STEP_ENUM = {"Ascending", "Descending", "Explicit"}
_TYPE_ENUM = {"Required", "Optional", "Recommended", "NotUsable", "CouldBeUsable"}
_ENUMS = {
    ("group", "type"): {"SelectAtLeastOne", "SelectAtMostOne", "SelectExactlyOne", "SelectAll", "SelectAny"},
    ("type", "name"): _TYPE_ENUM, ("defaultType", "name"): _TYPE_ENUM,
    ("fileDependency", "state"): {"Missing", "Inactive", "Active"},
    ("dependencies", "operator"): {"And", "Or"}, ("moduleDependencies", "operator"): {"And", "Or"},
    ("visible", "operator"): {"And", "Or"},
    ("plugins", "order"): _STEP_ENUM, ("installSteps", "order"): _STEP_ENUM,
    ("optionalFileGroups", "order"): _STEP_ENUM,
}
_REQUIRED_ATTRS = {
    "plugin": ("name",), "group": ("name", "type"), "installStep": ("name",),
    "file": ("source",), "folder": ("source",), "flag": ("name",), "image": ("path",),
    "fileDependency": ("file", "state"), "flagDependency": ("flag", "value"),
    "gameDependency": ("version",), "fommDependency": ("version",),
    "type": ("name",), "defaultType": ("name",),
}
_NO_CHILDREN = {"description", "moduleName", "flag", "file", "folder", "image", "moduleImage", "type",
                "defaultType", "fileDependency", "flagDependency", "gameDependency", "fommDependency"}


def _model_for(el, parent):
    """The content model name for `el`; `parent` is the parent's tag, or None for the root."""
    tag = el.tag
    if tag in _COMPOSITE:
        return "composite"
    if tag in _FILELIST:
        return "fileList"
    if tag in ("pattern", "patterns"):
        return None  # resolved by the caller, which knows the ancestors
    if tag in _MODELS:
        return tag
    if tag in _NO_CHILDREN or tag.endswith("Dependency"):
        return "empty"
    return None


def schema_errors(root):
    """[(path, message)] where the element tree breaks the ModConfig 5.0 content models. Empty = valid.

    `path` names the element and its ancestors (`installSteps/installStep 'Main'/.../plugin 'X'`);
    ElementTree keeps no line numbers, so the path is what the author searches for."""
    errors = []

    def label(el):
        name = el.get("name")
        return el.tag + (" '{}'".format(name) if name else "")

    def walk(el, stack, ancestors):
        here = "/".join(stack + [label(el)])
        if not stack and el.tag != "config":
            errors.append((here, "the root element must be <config>, not <{}>".format(el.tag)))
            return
        model = "config" if not stack else _model_for(el, ancestors[-1] if ancestors else None)
        if el.tag in ("pattern", "patterns"):
            owner = next((a for a in reversed(ancestors) if a in ("dependencyType", "conditionalFileInstalls")), None)
            model = "{}@{}".format(el.tag, owner) if owner else None
        if model is None or model not in _MODELS:
            errors.append((here, "element <{}> is not allowed here".format(el.tag)))
            return
        kids = [c for c in el if isinstance(c.tag, str)]
        seq = "".join(c.tag + "," for c in kids)
        if not re.fullmatch(_MODELS[model], seq):
            errors.append((here, _explain(el.tag, [c.tag for c in kids])))
        for attr in _REQUIRED_ATTRS.get(el.tag, ()):
            if el.get(attr) is None:
                errors.append((here, "<{}> is missing the required attribute '{}'".format(el.tag, attr)))
        for (tag, attr), allowed in _ENUMS.items():
            if el.tag == tag and el.get(attr) is not None and el.get(attr) not in allowed:
                errors.append((here, "<{} {}=\"{}\"> is not one of: {}".format(
                    tag, attr, el.get(attr), ", ".join(sorted(allowed)))))
        for c in kids:
            walk(c, stack + [label(el)], ancestors + [el.tag])

    walk(root, [], [])
    return errors


def _explain(tag, kids):
    found = ", ".join("<{}>".format(k) for k in kids) or "nothing"
    if tag == "plugin":
        return ("<plugin> children must be, in this order: description, [image], then files and/or "
                "conditionFlags (at least one of the two), then typeDescriptor. Found: " + found)
    if tag == "config":
        return ("<config> children must be, in this order: moduleName, [moduleImage], [moduleDependencies], "
                "[requiredInstallFiles], [installSteps], [conditionalFileInstalls]. Found: " + found)
    return "<{}> has the wrong child elements or the wrong order. Found: {}".format(tag, found)


def flag_issues(root):
    """Flag/value pairs a flagDependency reads that no <flag> sets: the option or pattern behind such a
    dependency can never be true."""
    setters = {(f.get("name"), (f.text or "").strip()) for f in root.iter("flag")}
    never = []
    for dep in root.iter("flagDependency"):
        pair = (dep.get("flag"), (dep.get("value") or "").strip())
        if pair not in setters and pair not in never:
            never.append(pair)
    return never
