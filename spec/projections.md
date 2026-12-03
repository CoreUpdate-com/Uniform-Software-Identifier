# Projections

## 1. Package URL: an exact mirror

Every USI of a package type has exactly one Package URL (PURL, ECMA-427), and
the conversion is lossless in both directions. USI invents nothing where PURL
already names something: `types.json` is generated from the PURL type
definitions (`tools/purl_types.py`), so type names, case rules and name
normalisation are those of PURL.

| USI | PURL |
|---|---|
| `usi:deb:ubuntu:26.04:curl:8.18.0-1ubuntu2.8` | `pkg:deb/ubuntu/curl@8.18.0-1ubuntu2.8?distro=ubuntu-26.04` |
| `usi:rpm:rhel:8:bind:32:9.11.20-5.el8?arch=x86_64` | `pkg:rpm/redhat/bind@9.11.20-5.el8?arch=x86_64&distro=rhel-8&epoch=32` |
| `usi:pypi:-:-:pycrypto:2.6.1` | `pkg:pypi/pycrypto@2.6.1` |
| `usi:npm:@angular:-:core:17.3.0` | `pkg:npm/%40angular/core@17.3.0` |
| `usi:maven:org.apache.logging.log4j:-:log4j-core:2.17.0` | `pkg:maven/org.apache.logging.log4j/log4j-core@2.17.0` |
| `usi:oci:-:-:nginx:sha256:4c0f…?repository_url=docker.io/library/nginx` | `pkg:oci/nginx@sha256:4c0f…?repository_url=docker.io%2Flibrary%2Fnginx` |

Mapping:

- **type**: identical.
- **namespace**: the PURL namespace segments joined by `/`, or `-`.
- **name**, **version**, **qualifiers**: identical. A PURL subpath is the
  `subpath` qualifier.
- **Distribution packages** (`deb`, `rpm`, `apk`, `alpm`) differ in shape, not
  in content. The USI namespace is the os-release `ID` and the release is a
  field; PURL has a vendor namespace and a `distro` qualifier written
  `<ID>-<release>`. The vendor comes from `registry/namespaces/` (`rhel` →
  `redhat`, `ol` → `oracle`) and is the `ID` itself for an unknown
  distribution. An rpm epoch is part of the USI version and the `epoch`
  qualifier in PURL.
- **A distribution PURL without `distro`** does not say which release it is. It
  converts to a pattern whose release is `*`, and that pattern converts back to
  the same PURL: `pkg:deb/ubuntu/dpkg@1.19.0.4` ↔ `usi:deb:ubuntu:*:dpkg:1.19.0.4`.

Conformance: `vectors/purl.json` holds the "validate" tests of the PURL
specification. `PURL → USI → PURL` gives the canonical PURL for all of them
except the three listed in `vectors/projections.json`
(`known_purl_test_differences`): two `distro` codenames rewritten as
`<ID>-<release>`, and one `git` test that lowercases where the PURL type
definition says the type is case-sensitive.

Product identifiers (type `-`) and the USI-only types (`appx`, `android`,
`ios`, `macos`, `patch`) have no Package URL: PURL has no type for them.

## 2. CPE 2.3: a syntactic projection

`usi.cpe.to_cpe23` returns a valid 11-attribute CPE 2.3 formatted string so
that a USI can travel through a field typed as CPE. It is lossy and one-way.

| USI | CPE 2.3 |
|---|---|
| `usi:-:-:-:curl:8.18.0` | `cpe:2.3:a:*:curl:8.18.0:*:*:*:*:*:*:*` |
| `usi:-:-:-:firefox_esr:140.5.0?arch=x64&lang=fr` | `cpe:2.3:a:*:firefox_esr:140.5.0:*:*:fr:*:*:x64:*` |
| `usi:deb:ubuntu:26.04:curl:8.18.0-1ubuntu2.8` | `cpe:2.3:a:ubuntu__26.04:curl:8.18.0-1ubuntu2.8:*:*:*:*:deb:*:*` |

- **part** is not in a USI: the class of a product (application, operating
  system, hardware) is a fact of the registry. The caller passes it.
- **vendor**: `*` for a product; `<namespace>__<release>` for an observed
  identifier.
- **target_sw**: the `tsw` qualifier, else the type of an observed identifier.
- `lang`, `edition` and `arch` go to language, sw_edition and target_hw.

This string is NOT the NVD name of the product.

## 3. NVD CPE names: a dictionary relation

The link between a product identifier and the CPE names NVD uses
(`haxx:curl`, `curl:curl`) is the `cpe` relation of the dictionary: several CPE
names for one USI, each marked exact, broader or narrower. It is built from the
NVD dictionary and match feeds, not computed from the string.
