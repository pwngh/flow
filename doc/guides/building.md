# Building

Each subproject builds on its own; there is no top-level build
system. For convenience, `./build.sh` bootstraps the two C
subprojects in order (and, on macOS, finds a Homebrew Bison if the
system one is too old):

```
./build.sh                 # build + test flowc, then flowd
./build.sh --no-test       # build only
```

To build them by hand — the natural order is `flowc` → `flowd` →
everything else, since the bindings link `libflowd.a` and load IR
produced by `flowc`:

```
(cd flowc       && ./configure && make && make test)
(cd flowd       && ./configure && make && make test)
(cd vscode-flow && ./install.sh)
```

`make test` reports a `PASS`/`FAIL` summary — flowc currently
reports `PASS 56  FAIL 0` and flowd `PASS 43  FAIL 0`.

The bindings under `bindings/python/` and `bindings/typescript/`
are working implementations; each links `libflowd.a` and builds
against it (see their respective READMEs for setup).

Per-subproject toolchain requirements (`flex`, `bison`,
libcurl, OpenSSL libcrypto, Node, Python) are documented in the
subproject READMEs. The C components target Linux x86_64 /
arm64 and macOS x86_64 / arm64; cJSON 1.7.x is vendored at
`flowd/src/cjson/`. CI (`.github/workflows/ci.yml`) builds flowc
and flowd under both GCC and Clang with `-std=c99 -pedantic -Wall
-Wextra -Werror` on every push and pull request, with separate
jobs for the sanitizer matrix (AddressSanitizer + UBSan, then
TSan), the trace/IR byte-identity contract, libFuzzer smoke over
the untrusted-input parsers, mandoc lint, diagnostic-code and
line-coverage ratchets, and a WebAssembly build of the `web/`
playground that is smoke-tested under node.
