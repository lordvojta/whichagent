#!/usr/bin/env python3
"""Package the VS Code extension as a .vsix with nothing but the standard
library, so installing it needs no npm, no vsce and no network.

    build-vsix.py [out.vsix]     prints the path it wrote
"""

import json
import os
import sys
import zipfile
from xml.sax.saxutils import escape

HERE = os.path.dirname(os.path.abspath(__file__))

CONTENT_TYPES = """<?xml version="1.0" encoding="utf-8"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension=".json" ContentType="application/json"/>
  <Default Extension=".js" ContentType="application/javascript"/>
  <Default Extension=".vsixmanifest" ContentType="text/xml"/>
</Types>
"""

MANIFEST = """<?xml version="1.0" encoding="utf-8"?>
<PackageManifest Version="2.0.0" xmlns="http://schemas.microsoft.com/developer/vsx-schema/2011"
                 xmlns:d="http://schemas.microsoft.com/developer/vsx-schema-design/2011">
  <Metadata>
    <Identity Language="en-US" Id="{name}" Version="{version}" Publisher="{publisher}"/>
    <DisplayName>{display}</DisplayName>
    <Description xml:space="preserve">{description}</Description>
    <Categories>Other</Categories>
    <Properties>
      <Property Id="Microsoft.VisualStudio.Code.Engine" Value="{engine}"/>
      <Property Id="Microsoft.VisualStudio.Code.ExtensionKind" Value="ui"/>
    </Properties>
  </Metadata>
  <Installation>
    <InstallationTarget Id="Microsoft.VisualStudio.Code"/>
  </Installation>
  <Dependencies/>
  <Assets>
    <Asset Type="Microsoft.VisualStudio.Code.Manifest" Path="extension/package.json" Addressable="true"/>
  </Assets>
</PackageManifest>
"""


def main():
    with open(os.path.join(HERE, "package.json")) as f:
        pkg = json.load(f)
    out = sys.argv[1] if len(sys.argv) > 1 else os.path.join(
        HERE, f"{pkg['name']}-{pkg['version']}.vsix")
    manifest = MANIFEST.format(
        name=escape(pkg["name"]), version=escape(pkg["version"]),
        publisher=escape(pkg["publisher"]), display=escape(pkg.get("displayName", pkg["name"])),
        description=escape(pkg.get("description", "")),
        engine=escape(pkg.get("engines", {}).get("vscode", "*")))
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", CONTENT_TYPES)
        z.writestr("extension.vsixmanifest", manifest)
        z.write(os.path.join(HERE, "package.json"), "extension/package.json")
        z.write(os.path.join(HERE, "extension.js"), "extension/extension.js")
    print(out)


if __name__ == "__main__":
    main()
