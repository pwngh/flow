/* tests/api/test_reads_never_write.c
 *
 * Reading a trace changes nothing in it.
 *
 *   1. reads_never_write: record a run whose tool output is large enough
 *      to land in values/, snapshot every file in the trace directory,
 *      then read it every way there is (trace_reader_open, every node,
 *      every value, `flowd trace`, `flowd trace --json`, `flowd diff`,
 *      `flowd replay`, `flowd rerun`) and snapshot again: the two
 *      snapshots must be byte-identical.
 *   2. audit_log_opt_in: with FLOWD_AUDIT_LOG naming a file outside the
 *      trace, each read appends one JSON line there and the trace still
 *      does not change; an audit log named inside a trace is not
 *      written, whichever trace is read.
 *
 * Runs from the flowd/ directory (tests/run.sh cd's there), so the CLI
 * is ./flowd.
 */

#include "flowd.h"
#include "trace.h"
#include "util.h"

#include <dirent.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

#include "cjson/cJSON.h"

#if defined(__GNUC__) && !defined(__clang__)
#pragma GCC diagnostic ignored "-Wformat-truncation"
#endif

static int g_pass = 0;
static int g_fail = 0;

static void ok(const char *n)   { printf("  ok %s\n", n);     g_pass++; }
static void fail(const char *n, const char *d) {
    printf("not ok %s\n    %s\n", n, d ? d : "(no detail)");  g_fail++;
}

#define ROOT     "/tmp/flowd-test-rnw"
#define IR_PATH  ROOT "/big.ir.json"
#define TRACES   ROOT "/traces"
#define RUN_DIR  TRACES "/big/exec_1970_01_01_abcdef"
#define RERUN_DIR ROOT "/rerun/big/exec_1970_01_01_abcdef"
#define BIG_LEN  70000   /* above the 64 KiB inline threshold */

static const char *IR =
    "{\"ir_version\":\"1.0\",\"types\":[],"
    " \"tools\":[{\"name\":\"pad\",\"input\":[{\"name\":\"x\",\"type\":\"int\"}],"
    "            \"output\":\"string\",\"effect\":{\"level\":\"deterministic\"}}],"
    " \"flows\":[{\"name\":\"big\","
    "   \"params\":[{\"name\":\"it\",\"type\":\"int\",\"implicit\":true}],"
    "   \"output\":\"string\",\"bindings\":[],"
    "   \"return\":{\"kind\":\"call\",\"tool\":\"pad\","
    "     \"args\":[{\"field\":\"x\",\"value\":{\"kind\":\"path\",\"segments\":[\"it\"]}}]}}]}";

static char *
tool_pad(const char *args, char **err, void *ctx)
{
    (void)args; (void)err; (void)ctx;
    char *out = malloc(BIG_LEN + 3);
    if (!out) return NULL;
    out[0] = '"';
    memset(out + 1, 'a', BIG_LEN);
    out[BIG_LEN + 1] = '"';
    out[BIG_LEN + 2] = '\0';
    return out;
}

static void
rm_rf(const char *path)
{
    char cmd[512];
    snprintf(cmd, sizeof cmd, "rm -rf '%s'", path);
    if (system(cmd) != 0) { /* best effort */ }
}

static char *
slurp(const char *path, size_t *len)
{
    FILE *fp = fopen(path, "rb");
    if (!fp) return NULL;
    fseek(fp, 0, SEEK_END);
    long sz = ftell(fp);
    rewind(fp);
    if (sz < 0) { fclose(fp); return NULL; }
    char *buf = malloc((size_t)sz + 1u);
    if (!buf) { fclose(fp); return NULL; }
    size_t got = fread(buf, 1, (size_t)sz, fp);
    fclose(fp);
    buf[got] = '\0';
    if (len) *len = got;
    return buf;
}

/* A snapshot: every path under a directory, in sorted order, followed by
 * its bytes. Two snapshots are equal only if no file was added, removed
 * or changed. */
typedef struct { char *buf; size_t len, cap; } snap_t;

static void
snap_put(snap_t *s, const char *p, size_t n)
{
    if (s->len + n + 1u > s->cap) {
        size_t cap = s->cap ? s->cap : 4096u;
        while (s->len + n + 1u > cap) cap *= 2u;
        s->buf = realloc(s->buf, cap);
        s->cap = cap;
    }
    memcpy(s->buf + s->len, p, n);
    s->len += n;
    s->buf[s->len++] = '\0';
}

static int cmp_str(const void *a, const void *b)
{
    return strcmp(*(char *const *)a, *(char *const *)b);
}

static void
snap_dir(snap_t *s, const char *dir)
{
    DIR *d = opendir(dir);
    if (!d) return;
    char  *names[256];
    size_t n = 0;
    struct dirent *e;
    while ((e = readdir(d)) && n < 256) {
        if (strcmp(e->d_name, ".") == 0 || strcmp(e->d_name, "..") == 0)
            continue;
        names[n++] = strdup(e->d_name);
    }
    closedir(d);
    qsort(names, n, sizeof names[0], cmp_str);
    for (size_t i = 0; i < n; i++) {
        char p[1024];
        snprintf(p, sizeof p, "%s/%s", dir, names[i]);
        struct stat st;
        if (stat(p, &st) == 0 && S_ISDIR(st.st_mode)) {
            snap_put(s, p, strlen(p));
            snap_dir(s, p);
        } else {
            size_t len = 0;
            char *c = slurp(p, &len);
            snap_put(s, p, strlen(p));
            snap_put(s, c ? c : "", c ? len : 0);
            free(c);
        }
        free(names[i]);
    }
}

static snap_t
snapshot(const char *dir)
{
    snap_t s = {0};
    snap_dir(&s, dir);
    return s;
}

static int
snap_equal(const snap_t *a, const snap_t *b)
{
    return a->len == b->len && memcmp(a->buf, b->buf, a->len) == 0;
}

static int
record_run(void)
{
    rm_rf(ROOT);
    mkdir(ROOT, 0755);
    FILE *fp = fopen(IR_PATH, "wb");
    if (!fp) return -1;
    fputs(IR, fp);
    fclose(fp);

    flowd_runtime *rt = flowd_load_ir(IR);
    if (!rt) return -1;
    if (flowd_register_tool(rt, "pad", FLOWD_EFFECT_DETERMINISTIC,
                            "(int) -> string", tool_pad, "v1", NULL) != 0) {
        flowd_destroy(rt);
        return -1;
    }
    char *susp = NULL;
    char *out = flowd_run(rt, "1", TRACES, &susp);
    int rc = out ? 0 : -1;
    free(out);
    free(susp);
    flowd_destroy(rt);
    return rc;
}

/* Every read the runtime and the CLI offer, on RUN_DIR. */
static void
read_every_way(const char *caller)
{
    DiagStream *diag = diag_create();
    diag_record_only(diag);
    trace_reader_t *r = trace_reader_open(RUN_DIR, caller, diag);
    if (r) {
        size_t nc = trace_reader_node_count(r);
        for (size_t i = 0; i < nc; i++) {
            char id[32];
            snprintf(id, sizeof id, "n%zu", i);
            cJSON *node = trace_reader_node(r, id);
            cJSON_Delete(node);
            char *in  = trace_reader_invocation_inputs(r, id, 0);
            char *out = trace_reader_invocation_output(r, id, 0);
            free(in); free(out);
        }
        DIR *d = opendir(RUN_DIR "/values");
        struct dirent *e;
        while (d && (e = readdir(d))) {
            char *dot = strstr(e->d_name, ".json");
            if (!dot) continue;
            char hash[128];
            snprintf(hash, sizeof hash, "sha256:%.*s",
                     (int)(dot - e->d_name), e->d_name);
            cJSON *v = trace_reader_value(r, hash);
            cJSON_Delete(v);
        }
        if (d) closedir(d);
        trace_reader_close(r);
    }
    diag_destroy(diag);

    const char *cmds[] = {
        "./flowd trace " RUN_DIR " > /dev/null 2>&1",
        "./flowd trace " RUN_DIR " --json > /dev/null 2>&1",
        "./flowd diff " RUN_DIR " " RUN_DIR " > /dev/null 2>&1",
        "./flowd replay " RUN_DIR " " RUN_DIR " > /dev/null 2>&1",
        "./flowd rerun " IR_PATH " " RUN_DIR " --trace-dir " ROOT "/rerun"
            " > /dev/null 2>&1",
    };
    for (size_t i = 0; i < sizeof cmds / sizeof cmds[0]; i++) {
        if (system(cmds[i]) != 0) fail("read/cli", cmds[i]);
    }
}

static void
test_reads_never_write(void)
{
    unsetenv("FLOWD_AUDIT_LOG");
    if (record_run() != 0) { fail("rnw/record", "flowd_run failed"); return; }

    DIR *d = opendir(RUN_DIR "/values");
    int has_value = 0;
    struct dirent *e;
    while (d && (e = readdir(d))) if (strstr(e->d_name, ".json")) has_value = 1;
    if (d) closedir(d);
    if (has_value) ok("rnw/value-in-store");
    else fail("rnw/value-in-store", "no file under values/");

    snap_t before = snapshot(RUN_DIR);
    read_every_way("rnw-test");
    snap_t after = snapshot(RUN_DIR);
    if (before.len > 0 && snap_equal(&before, &after)) ok("rnw/zero-bytes-changed");
    else fail("rnw/zero-bytes-changed", "the trace directory changed on read");
    free(before.buf);
    free(after.buf);
}

static void
test_audit_log_opt_in(void)
{
    if (record_run() != 0) { fail("audit/record", "flowd_run failed"); return; }
    const char *alog = ROOT "/audit.jsonl";
    setenv("FLOWD_AUDIT_LOG", alog, 1);

    snap_t before = snapshot(RUN_DIR);
    read_every_way("audit-test");
    snap_t after = snapshot(RUN_DIR);
    if (snap_equal(&before, &after)) ok("audit/trace-unchanged");
    else fail("audit/trace-unchanged", "the trace directory changed on read");
    free(before.buf);
    free(after.buf);

    char *log = slurp(alog, NULL);
    if (log && strstr(log, "\"event\":\"trace_read\",\"caller\":\"audit-test\"") &&
               strstr(log, "\"event\":\"value_read\",\"caller\":\"audit-test\"") &&
               strstr(log, "\"caller\":\"flowd-cli\"")) {
        ok("audit/reads-recorded-outside");
    } else {
        fail("audit/reads-recorded-outside", log ? log : "audit log not written");
    }
    /* Every line is one JSON object. */
    int lines_ok = log != NULL;
    for (char *p = log, *nl; p && *p; p = nl + 1) {
        nl = strchr(p, '\n');
        if (!nl) { lines_ok = 0; break; }
        *nl = '\0';
        cJSON *j = cJSON_ParseWithOpts(p, NULL, 1);
        if (!j) lines_ok = 0;
        cJSON_Delete(j);
    }
    if (lines_ok) ok("audit/json-lines");
    else fail("audit/json-lines", "a line is not one JSON object");
    free(log);

    /* An audit log named inside a trace is not written: not while that
     * trace is read, and not while another trace is read either. */
    setenv("FLOWD_AUDIT_LOG", RUN_DIR "/nodes/audit.log", 1);
    snap_t b2 = snapshot(RUN_DIR);
    read_every_way("inside-test");
    if (system("./flowd diff " RERUN_DIR " " RUN_DIR " > /dev/null 2>&1") != 0 ||
        system("./flowd trace " RERUN_DIR " > /dev/null 2>&1") != 0)
        fail("audit/inside-cli", "flowd diff or trace failed");
    /* Nor through a symlink or a hard link outside the trace that
     * points into it. */
    unlink(ROOT "/link.log");
    if (symlink(RUN_DIR "/nodes/n0.json", ROOT "/link.log") != 0)
        fail("audit/symlink-setup", "symlink failed");
    setenv("FLOWD_AUDIT_LOG", ROOT "/link.log", 1);
    read_every_way("link-test");
    unlink(ROOT "/hard.log");
    if (link(RUN_DIR "/nodes/n1.json", ROOT "/hard.log") != 0)
        fail("audit/hardlink-setup", "link failed");
    setenv("FLOWD_AUDIT_LOG", ROOT "/hard.log", 1);
    read_every_way("hard-test");
    snap_t a2 = snapshot(RUN_DIR);
    if (snap_equal(&b2, &a2)) ok("audit/inside-trace-not-written");
    else fail("audit/inside-trace-not-written", "audit log written into a trace");
    free(b2.buf);
    free(a2.buf);
    unsetenv("FLOWD_AUDIT_LOG");
}

int
main(void)
{
    setenv("SOURCE_DATE_EPOCH", "0", 1);
    setenv("FLOWD_EXECUTION_ID_SUFFIX", "abcdef", 1);
    test_reads_never_write();
    test_audit_log_opt_in();
    rm_rf(ROOT);
    printf("\nPASS %d  FAIL %d\n", g_pass, g_fail);
    return g_fail == 0 ? 0 : 1;
}
