/* tests/api/test_execution_id.c
 *
 * flowd_last_execution_id names the record the most recent run,
 * resume or replay wrote on a handle. Each case checks the id against
 * the manifest on disk, so a host never has to diff the trace
 * directory to find its own record.
 *
 * Exit 0 on success, non-zero on failure (run.sh checks the code).
 */
#include <dirent.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <unistd.h>

#include "flowd.h"

#if defined(__GNUC__) && !defined(__clang__)
#pragma GCC diagnostic ignored "-Wformat-truncation"
#endif

#define ROOT   "/tmp/flowd-test-execid"
#define REPLAY "/tmp/flowd-test-execid-replay"

static int g_fail = 0;
static void ok(const char *m)  { printf("  ok   %s\n", m); }
static void bad(const char *m, const char *d) {
    printf("  FAIL %s (%s)\n", m, d ? d : "null"); g_fail = 1;
}

/* Remove a tree without following symlinks: a link is removed, never
 * the files it points at. */
static void rm_rf(const char *path) {
    struct stat st;
    if (lstat(path, &st) != 0) return;
    if (!S_ISDIR(st.st_mode)) { unlink(path); return; }
    DIR *d = opendir(path);
    if (!d) return;
    struct dirent *e;
    while ((e = readdir(d))) {
        if (!strcmp(e->d_name, ".") || !strcmp(e->d_name, "..")) continue;
        char c[1024]; snprintf(c, sizeof c, "%s/%s", path, e->d_name);
        rm_rf(c);
    }
    closedir(d); rmdir(path);
}

static char *t_deter(const char *a, char **e, void *u) {
    (void)a; (void)e; (void)u; return strdup("42");
}
static char *t_broken(const char *a, char **e, void *u) {
    (void)a; (void)u; *e = strdup("boom"); return NULL;
}

/* Three flows: `f` completes, `broken` fails inside a tool, `gate`
 * suspends on await_human_approval. */
static const char *IR =
 "{\"ir_version\":\"1.0\",\"types\":[],"
 "\"tools\":["
  "{\"name\":\"deter\",\"input\":[{\"name\":\"x\",\"type\":\"int\"}],\"output\":\"int\",\"effect\":{\"level\":\"deterministic\"}},"
  "{\"name\":\"broken\",\"input\":[{\"name\":\"x\",\"type\":\"int\"}],\"output\":\"int\",\"effect\":{\"level\":\"deterministic\"}},"
  "{\"name\":\"await_human_approval\",\"input\":[{\"name\":\"x\",\"type\":\"int\"}],\"output\":\"int\",\"effect\":{\"level\":\"mutation\"}}],"
 "\"flows\":["
  "{\"name\":\"f\",\"params\":[{\"name\":\"it\",\"type\":\"int\",\"implicit\":true}],\"output\":\"int\",\"bindings\":[],"
   "\"return\":{\"kind\":\"call\",\"tool\":\"deter\",\"args\":[{\"field\":\"x\",\"value\":{\"kind\":\"path\",\"segments\":[\"it\"]}}]}},"
  "{\"name\":\"broken\",\"params\":[{\"name\":\"it\",\"type\":\"int\",\"implicit\":true}],\"output\":\"int\",\"bindings\":[],"
   "\"return\":{\"kind\":\"call\",\"tool\":\"broken\",\"args\":[{\"field\":\"x\",\"value\":{\"kind\":\"path\",\"segments\":[\"it\"]}}]}},"
  "{\"name\":\"gate\",\"params\":[{\"name\":\"it\",\"type\":\"int\",\"implicit\":true}],\"output\":\"int\",\"bindings\":[],"
   "\"return\":{\"kind\":\"call\",\"tool\":\"await_human_approval\",\"args\":[{\"field\":\"x\",\"value\":{\"kind\":\"path\",\"segments\":[\"it\"]}}]}}]}";

/* True when <root>/<flow>/<id>/manifest.json exists and records this
 * id with the wanted status. */
static int
manifest_has(const char *root, const char *flow, const char *id,
             const char *status)
{
    char path[1024], want_id[160], want_st[64];
    snprintf(path, sizeof path, "%s/%s/%s/manifest.json", root, flow, id);
    FILE *f = fopen(path, "rb");
    if (!f) return 0;
    char buf[8192];
    size_t n = fread(buf, 1, sizeof buf - 1u, f);
    fclose(f);
    buf[n] = '\0';
    snprintf(want_id, sizeof want_id, "\"execution_id\": \"%s\"", id);
    snprintf(want_st, sizeof want_st, "\"status\": \"%s\"", status);
    return strstr(buf, want_id) != NULL && strstr(buf, want_st) != NULL;
}

int main(void) {
    rm_rf(ROOT);
    rm_rf(REPLAY);

    flowd_runtime *rt = flowd_load_ir(IR);
    if (!rt) { printf("  FAIL load\n"); return 1; }
    flowd_register_tool(rt, "deter",  FLOWD_EFFECT_DETERMINISTIC, NULL, t_deter,  "v1", NULL);
    flowd_register_tool(rt, "broken", FLOWD_EFFECT_DETERMINISTIC, NULL, t_broken, "v1", NULL);

    char *id = flowd_last_execution_id(rt);
    if (id == NULL) ok("no id before the first run");
    else bad("no id before the first run", id);
    free(id);
    if (flowd_last_execution_id(NULL) == NULL) ok("NULL handle gives NULL");
    else bad("NULL handle gives NULL", "non-NULL");

    /* A completed run. Another writer's directory sits in the same
     * flow directory; the id must still be this run's. */
    mkdir(ROOT, 0755);
    mkdir(ROOT "/f", 0755);
    mkdir(ROOT "/f/exec_2099_01_01_ffffff", 0755);
    char *susp = NULL;
    char *out = flowd_run(rt, "7", ROOT, &susp);
    char *run_id = flowd_last_execution_id(rt);
    if (out && run_id && manifest_has(ROOT, "f", run_id, "complete"))
        ok("completed run reports its record");
    else bad("completed run reports its record", run_id);
    free(out);

    /* Reading does not clear. */
    id = flowd_last_execution_id(rt);
    if (id && run_id && strcmp(id, run_id) == 0) ok("id survives a second read");
    else bad("id survives a second read", id);
    free(id);

    /* A replay reports the new record under the replay root. */
    char orig[1024];
    snprintf(orig, sizeof orig, "%s/f/%s", ROOT, run_id ? run_id : "");
    out = flowd_replay(rt, "f", orig, REPLAY, NULL);
    id = flowd_last_execution_id(rt);
    if (out && id && manifest_has(REPLAY, "f", id, "complete"))
        ok("replay reports the replay record");
    else bad("replay reports the replay record", id);
    free(out); free(id);

    /* A run that fails inside a tool still wrote a record. */
    out = flowd_run_named(rt, "broken", "7", ROOT, &susp);
    id = flowd_last_execution_id(rt);
    char *err = flowd_last_error_json(rt);
    if (!out && err && strstr(err, "R101") && id
        && manifest_has(ROOT, "broken", id, "failed"))
        ok("failed run reports its record");
    else bad("failed run reports its record", id);
    free(out); free(id); free(err);

    /* A call that never opens a trace reports nothing, not the id of
     * the call before it. */
    out = flowd_run_named(rt, "nope", "7", ROOT, &susp);
    id = flowd_last_execution_id(rt);
    if (!out && id == NULL) ok("unknown flow leaves no id");
    else bad("unknown flow leaves no id", id);
    free(out); free(id); free(flowd_last_error_json(rt));

    out = flowd_run(rt, "7", ROOT, &susp);
    free(out);
    out = flowd_run(rt, "7", NULL, &susp);
    id = flowd_last_execution_id(rt);
    if (out && id == NULL) ok("run without a trace directory leaves no id");
    else bad("run without a trace directory leaves no id", id);
    free(out); free(id);

    /* A suspended run reports the suspended record; resuming it
     * reports the new one. */
    out = flowd_run_named(rt, "gate", "7", ROOT, &susp);
    char *susp_id = flowd_last_execution_id(rt);
    if (!out && susp && susp_id && manifest_has(ROOT, "gate", susp_id, "suspended"))
        ok("suspended run reports the suspended record");
    else bad("suspended run reports the suspended record", susp_id);
    free(out);

    char *again = NULL;
    out = susp ? flowd_resume(rt, susp, "9", &again) : NULL;
    id = flowd_last_execution_id(rt);
    if (out && id && susp_id && strcmp(id, susp_id) != 0
        && manifest_has(ROOT, "gate", id, "complete"))
        ok("resume reports the resumed record");
    else bad("resume reports the resumed record", id);
    free(out); free(id); free(again);

    free(susp); free(susp_id); free(run_id);
    flowd_destroy(rt);
    printf("test_execution_id: %s\n", g_fail ? "FAIL" : "PASS");
    return g_fail;
}
