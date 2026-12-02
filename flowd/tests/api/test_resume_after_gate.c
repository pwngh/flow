/* tests/api/test_resume_after_gate.c
 *
 * Resume when steps follow the approval gate.
 *
 *   flow after(string) -> bool {
 *     r = record(it)                  mutation, before the gate
 *     f = try flaky(it) else false    mutation that fails, caught
 *     a = await_human_approval(it)
 *     n = lookup(a.approver)          deterministic, after the gate
 *     j = judge(a.approver)           model, after the gate
 *     notify(a.approver)              mutation, after the gate
 *   }
 *
 *   flow late(string) -> bool {
 *     a = await_human_approval(it)
 *     n = notify(a.approver)          mutation, after the gate
 *     flaky(a.approver)               fails, after the gate
 *   }
 *
 *   flow twice(string) -> bool {
 *     a = await_human_approval(it)
 *     r = record(a.approver)
 *     b = await_human_approval(a.approver)
 *     notify(b.approver)
 *   }
 *
 * Each tool counts its calls. Resume must run the steps after the gate
 * once, write a complete trace, and call nothing before the gate again:
 * not the mutation that succeeded, and not the one that failed. Replay
 * of the suspended record is refused with R158. Replay of the resumed
 * record restores every node, the decision included, and calls nothing.
 * A resume that fails after a step past the gate ran spends the token,
 * so a retry cannot repeat that step.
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
#include "trace.h"
#include "util.h"

#include "cjson/cJSON.h"

#if defined(__GNUC__) && !defined(__clang__)
#pragma GCC diagnostic ignored "-Wformat-truncation"
#endif

#define ROOT   "/tmp/flowd-test-rag"
#define REPLAY "/tmp/flowd-test-rag-replay"

static int g_fail = 0;
static void ok(const char *m)  { printf("  ok   %s\n", m); }
static void bad(const char *m, const char *d) {
    printf("  FAIL %s (%s)\n", m, d ? d : "null"); g_fail = 1;
}
static void check(int cond, const char *m, const char *d) {
    if (cond) ok(m); else bad(m, d);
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

static int  n_record, n_flaky, n_lookup, n_judge, n_notify;
static char g_notified[128];

static char *t_record(const char *a, char **e, void *u) {
    (void)a; (void)e; (void)u; n_record++; return strdup("true");
}
static char *t_flaky(const char *a, char **e, void *u) {
    (void)a; (void)u; n_flaky++; *e = strdup("flaky is down"); return NULL;
}
static char *t_lookup(const char *a, char **e, void *u) {
    (void)a; (void)e; (void)u; n_lookup++; return strdup("7");
}
static char *t_judge(const char *a, char **e, void *u) {
    (void)a; (void)e; (void)u; n_judge++; return strdup("9");
}
static char *t_notify(const char *a, char **e, void *u) {
    (void)e; (void)u; n_notify++;
    snprintf(g_notified, sizeof g_notified, "%s", a);
    return strdup("true");
}

static const char *IR =
    "{\"ir_version\":\"1.0\",\"types\":[{\"name\":\"Approval\",\"kind\":\"record\",\"fields\":[{\"name\":\"approver\",\"type\":\"string\"},{\"name\":\"ok\",\"type\":\"bool\"}]}],"
    "\"tools\":["
    "{\"name\":\"await_human_approval\",\"input\":[{\"name\":\"prompt\",\"type\":\"string\"}],\"output\":\"Approval\",\"effect\":{\"level\":\"mutation\"}},"
    "{\"name\":\"record\",\"input\":[{\"name\":\"what\",\"type\":\"string\"}],\"output\":\"bool\",\"effect\":{\"level\":\"mutation\"}},"
    "{\"name\":\"flaky\",\"input\":[{\"name\":\"what\",\"type\":\"string\"}],\"output\":\"bool\",\"effect\":{\"level\":\"mutation\"}},"
    "{\"name\":\"lookup\",\"input\":[{\"name\":\"who\",\"type\":\"string\"}],\"output\":\"int\",\"effect\":{\"level\":\"deterministic\"}},"
    "{\"name\":\"judge\",\"input\":[{\"name\":\"who\",\"type\":\"string\"}],\"output\":\"int\",\"effect\":{\"level\":\"model\",\"model\":\"judge-v1\"}},"
    "{\"name\":\"notify\",\"input\":[{\"name\":\"who\",\"type\":\"string\"}],\"output\":\"bool\",\"effect\":{\"level\":\"mutation\"}}],"
    "\"flows\":["
    "{\"name\":\"after\",\"params\":[{\"name\":\"it\",\"type\":\"string\",\"implicit\":true}],\"output\":\"bool\",\"bindings\":["
    "{\"name\":\"r\",\"expr\":{\"kind\":\"call\",\"tool\":\"record\",\"args\":[{\"field\":\"what\",\"value\":{\"kind\":\"path\",\"segments\":[\"it\"]}}]}},"
    "{\"name\":\"f\",\"expr\":{\"kind\":\"try_else\",\"try\":{\"kind\":\"call\",\"tool\":\"flaky\",\"args\":[{\"field\":\"what\",\"value\":{\"kind\":\"path\",\"segments\":[\"it\"]}}]},\"else\":{\"kind\":\"literal\",\"value\":false,\"type\":\"bool\"}}},"
    "{\"name\":\"a\",\"expr\":{\"kind\":\"call\",\"tool\":\"await_human_approval\",\"args\":[{\"field\":\"prompt\",\"value\":{\"kind\":\"path\",\"segments\":[\"it\"]}}]}},"
    "{\"name\":\"n\",\"expr\":{\"kind\":\"call\",\"tool\":\"lookup\",\"args\":[{\"field\":\"who\",\"value\":{\"kind\":\"path\",\"segments\":[\"a\",\"approver\"]}}]}},"
    "{\"name\":\"j\",\"expr\":{\"kind\":\"call\",\"tool\":\"judge\",\"args\":[{\"field\":\"who\",\"value\":{\"kind\":\"path\",\"segments\":[\"a\",\"approver\"]}}]}}],"
    "\"return\":{\"kind\":\"call\",\"tool\":\"notify\",\"args\":[{\"field\":\"who\",\"value\":{\"kind\":\"path\",\"segments\":[\"a\",\"approver\"]}}]}},"
    "{\"name\":\"late\",\"params\":[{\"name\":\"it\",\"type\":\"string\",\"implicit\":true}],\"output\":\"bool\",\"bindings\":["
    "{\"name\":\"a\",\"expr\":{\"kind\":\"call\",\"tool\":\"await_human_approval\",\"args\":[{\"field\":\"prompt\",\"value\":{\"kind\":\"path\",\"segments\":[\"it\"]}}]}},"
    "{\"name\":\"n\",\"expr\":{\"kind\":\"call\",\"tool\":\"notify\",\"args\":[{\"field\":\"who\",\"value\":{\"kind\":\"path\",\"segments\":[\"a\",\"approver\"]}}]}}],"
    "\"return\":{\"kind\":\"call\",\"tool\":\"flaky\",\"args\":[{\"field\":\"what\",\"value\":{\"kind\":\"path\",\"segments\":[\"a\",\"approver\"]}}]}},"
    "{\"name\":\"twice\",\"params\":[{\"name\":\"it\",\"type\":\"string\",\"implicit\":true}],\"output\":\"bool\",\"bindings\":["
    "{\"name\":\"a\",\"expr\":{\"kind\":\"call\",\"tool\":\"await_human_approval\",\"args\":[{\"field\":\"prompt\",\"value\":{\"kind\":\"path\",\"segments\":[\"it\"]}}]}},"
    "{\"name\":\"r\",\"expr\":{\"kind\":\"call\",\"tool\":\"record\",\"args\":[{\"field\":\"what\",\"value\":{\"kind\":\"path\",\"segments\":[\"a\",\"approver\"]}}]}},"
    "{\"name\":\"b\",\"expr\":{\"kind\":\"call\",\"tool\":\"await_human_approval\",\"args\":[{\"field\":\"prompt\",\"value\":{\"kind\":\"path\",\"segments\":[\"a\",\"approver\"]}}]}}],"
    "\"return\":{\"kind\":\"call\",\"tool\":\"notify\",\"args\":[{\"field\":\"who\",\"value\":{\"kind\":\"path\",\"segments\":[\"b\",\"approver\"]}}]}}]}";

static flowd_runtime *
load(void)
{
    flowd_runtime *rt = flowd_load_ir(IR);
    if (!rt) return NULL;
    flowd_register_tool(rt, "record", FLOWD_EFFECT_MUTATION, NULL, t_record, "v1", NULL);
    flowd_register_tool(rt, "flaky",  FLOWD_EFFECT_MUTATION, NULL, t_flaky,  "v1", NULL);
    flowd_register_tool(rt, "lookup", FLOWD_EFFECT_DETERMINISTIC, NULL, t_lookup, "v1", NULL);
    flowd_register_tool(rt, "notify", FLOWD_EFFECT_MUTATION, NULL, t_notify, "v1", NULL);
    flowd_register_model(rt, "judge", NULL, t_judge, "v1", NULL);
    return rt;
}

static void
counts(char *buf, size_t cap)
{
    snprintf(buf, cap, "record=%d flaky=%d lookup=%d judge=%d notify=%d",
             n_record, n_flaky, n_lookup, n_judge, n_notify);
}

/* The directory of the record the last call on rt wrote. */
static char *
last_dir(flowd_runtime *rt, const char *root, const char *flow)
{
    static char p[1024];
    char *id = flowd_last_execution_id(rt);
    snprintf(p, sizeof p, "%s/%s/%s", root, flow, id ? id : "(none)");
    free(id);
    return p;
}

/* One line per node: "<kind>:<mode>:<ok|err>". mode is the replay_of
 * mode, or "live" when the node has none. */
static void
describe(const char *dir, char *out, size_t cap)
{
    out[0] = '\0';
    DiagStream *diag = diag_create();
    diag_record_only(diag);
    trace_reader_t *r = trace_reader_open(dir, "t", diag);
    if (!r) { snprintf(out, cap, "(unreadable)"); diag_destroy(diag); return; }
    const cJSON *st = cJSON_GetObjectItemCaseSensitive(
        trace_reader_manifest(r), "status");
    size_t off = (size_t)snprintf(out, cap, "%s",
        cJSON_IsString(st) ? st->valuestring : "?");
    size_t n = trace_reader_node_count(r);
    for (size_t i = 0; i < n && off < cap; i++) {
        char id[32]; snprintf(id, sizeof id, "n%zu", i);
        cJSON *node = trace_reader_node(r, id);
        if (!node) { off += (size_t)snprintf(out + off, cap - off, " missing"); continue; }
        cJSON *kind = cJSON_GetObjectItemCaseSensitive(node, "node_kind");
        cJSON *rof  = cJSON_GetObjectItemCaseSensitive(node, "replay_of");
        cJSON *mode = rof ? cJSON_GetObjectItemCaseSensitive(rof, "mode") : NULL;
        cJSON *errs = cJSON_GetObjectItemCaseSensitive(node, "errors");
        off += (size_t)snprintf(out + off, cap - off, " %s:%s:%s",
            cJSON_IsString(kind) ? kind->valuestring : "?",
            cJSON_IsString(mode) ? mode->valuestring : "live",
            cJSON_IsObject(errs) ? "err" : "ok");
        cJSON_Delete(node);
    }
    trace_reader_close(r);
    diag_destroy(diag);
}

static void
test_steps_after_the_gate(void)
{
    flowd_runtime *rt = load();
    if (!rt) { bad("after/load", NULL); return; }
    char c[128], d[1024];

    char *susp = NULL;
    char *out = flowd_run_named(rt, "after", "\"wire 500\"", ROOT, &susp);
    counts(c, sizeof c);
    check(out == NULL && susp != NULL, "after/run suspends", out);
    check(strcmp(c, "record=1 flaky=1 lookup=0 judge=0 notify=0") == 0,
          "after/only the steps before the gate ran", c);
    free(out);
    char suspended_dir[1024];
    snprintf(suspended_dir, sizeof suspended_dir, "%s",
             last_dir(rt, ROOT, "after"));

    char *again = NULL;
    out = susp ? flowd_resume(rt, susp, "{\"approver\":\"ops\",\"ok\":true}",
                              &again) : NULL;
    char *err = flowd_last_error_json(rt);
    check(out != NULL && strcmp(out, "true") == 0 && again == NULL,
          "after/resume completes", err ? err : out);
    counts(c, sizeof c);
    check(strcmp(c, "record=1 flaky=1 lookup=1 judge=1 notify=1") == 0,
          "after/steps after the gate ran once, nothing before it ran again", c);
    check(strstr(g_notified, "ops") != NULL,
          "after/the decision reached the step after the gate", g_notified);
    free(err);

    char resumed_dir[1024];
    snprintf(resumed_dir, sizeof resumed_dir, "%s",
             last_dir(rt, ROOT, "after"));
    describe(resumed_dir, d, sizeof d);
    check(strcmp(d, "complete"
                    " input:restored_from_trace:ok"
                    " tool_call:restored_from_trace:ok"
                    " tool_call:restored_from_trace:err"
                    " suspension:re_invoked:ok"
                    " tool_call:live:ok"
                    " model_call:live:ok"
                    " tool_call:live:ok"
                    " output:re_invoked:ok") == 0,
          "after/resumed trace is complete", d);

    /* Replay of the suspended record: refused, with a reason. */
    char *rep = flowd_replay(rt, "after", suspended_dir, REPLAY, NULL);
    err = flowd_last_error_json(rt);
    check(rep == NULL && err && strstr(err, "R158") && strstr(err, "suspended"),
          "after/replay of the suspended record is refused (R158)", err);
    free(rep); free(err);

    /* Replay of the resumed record: every node restored, nothing run. */
    rep = flowd_replay(rt, "after", resumed_dir, REPLAY, NULL);
    err = flowd_last_error_json(rt);
    check(rep && out && strcmp(rep, out) == 0,
          "after/replay of the resumed record gives the same output",
          err ? err : rep);
    counts(c, sizeof c);
    check(strcmp(c, "record=1 flaky=1 lookup=1 judge=1 notify=1") == 0,
          "after/replay called no tool", c);
    describe(last_dir(rt, REPLAY, "after"), d, sizeof d);
    check(strcmp(d, "complete"
                    " input:restored_from_trace:ok"
                    " tool_call:restored_from_trace:ok"
                    " tool_call:restored_from_trace:err"
                    " suspension:restored_from_trace:ok"
                    " tool_call:restored_from_trace:ok"
                    " model_call:restored_from_trace:ok"
                    " tool_call:restored_from_trace:ok"
                    " output:restored_from_trace:ok") == 0,
          "after/replay trace restores every node", d);
    free(rep); free(err);

    /* A replay with nowhere to write cannot restore by node id. It must
     * stop, not run the tools again. */
    rep = flowd_replay(rt, "after", resumed_dir, "", NULL);
    err = flowd_last_error_json(rt);
    counts(c, sizeof c);
    check(rep == NULL && err && strstr(err, "R155")
          && strcmp(c, "record=1 flaky=1 lookup=1 judge=1 notify=1") == 0,
          "after/replay without a trace directory runs nothing", err ? err : c);
    free(rep); free(err);

    free(out); free(susp); free(again);
    flowd_destroy(rt);
}

static void
test_two_gates(void)
{
    n_record = n_flaky = n_lookup = n_judge = n_notify = 0;
    g_notified[0] = '\0';
    flowd_runtime *rt = load();
    if (!rt) { bad("twice/load", NULL); return; }
    char c[128], d[1024];

    char *s1 = NULL, *s2 = NULL, *s3 = NULL;
    char *out = flowd_run_named(rt, "twice", "\"go\"", ROOT, &s1);
    check(out == NULL && s1 != NULL, "twice/run suspends at the first gate", out);
    free(out);

    out = s1 ? flowd_resume(rt, s1, "{\"approver\":\"first\",\"ok\":true}", &s2)
             : NULL;
    counts(c, sizeof c);
    check(out == NULL && s2 != NULL
          && strcmp(c, "record=1 flaky=0 lookup=0 judge=0 notify=0") == 0,
          "twice/resume runs on to the second gate and suspends", c);
    free(out);

    out = s2 ? flowd_resume(rt, s2, "{\"approver\":\"second\",\"ok\":true}", &s3)
             : NULL;
    char *err = flowd_last_error_json(rt);
    counts(c, sizeof c);
    check(out && strcmp(out, "true") == 0 && s3 == NULL,
          "twice/second resume completes", err ? err : out);
    check(strcmp(c, "record=1 flaky=0 lookup=0 judge=0 notify=1") == 0
          && strstr(g_notified, "second") != NULL,
          "twice/the step between the gates ran once", c);
    describe(last_dir(rt, ROOT, "twice"), d, sizeof d);
    check(strcmp(d, "complete"
                    " input:restored_from_trace:ok"
                    " suspension:restored_from_trace:ok"
                    " tool_call:restored_from_trace:ok"
                    " suspension:re_invoked:ok"
                    " tool_call:live:ok"
                    " output:re_invoked:ok") == 0,
          "twice/final trace is complete", d);
    free(err);

    char final_dir[1024];
    snprintf(final_dir, sizeof final_dir, "%s", last_dir(rt, ROOT, "twice"));
    char *rep = flowd_replay(rt, "twice", final_dir, REPLAY, NULL);
    err = flowd_last_error_json(rt);
    counts(c, sizeof c);
    check(rep && out && strcmp(rep, out) == 0
          && strcmp(c, "record=1 flaky=0 lookup=0 judge=0 notify=1") == 0,
          "twice/replay of the final record restores both decisions",
          err ? err : c);
    free(rep); free(err);

    free(out); free(s1); free(s2); free(s3);
    flowd_destroy(rt);
}

static void
test_failed_resume_spends_the_token(void)
{
    n_record = n_flaky = n_lookup = n_judge = n_notify = 0;
    flowd_runtime *rt = load();
    if (!rt) { bad("late/load", NULL); return; }
    char c[128];
    const char *decision = "{\"approver\":\"ops\",\"ok\":true}";

    char *s1 = NULL, *s2 = NULL;
    char *out = flowd_run_named(rt, "late", "\"go\"", ROOT, &s1);
    check(out == NULL && s1 != NULL, "late/run suspends", out);
    free(out);

    /* A decision of the wrong type fails before any later step runs.
     * The token stays usable so the host can correct it. */
    out = s1 ? flowd_resume(rt, s1, "{\"approver\":7}", &s2) : NULL;
    char *err = flowd_last_error_json(rt);
    counts(c, sizeof c);
    check(out == NULL && err && !strstr(err, "R159")
          && strcmp(c, "record=0 flaky=0 lookup=0 judge=0 notify=0") == 0,
          "late/a bad decision fails and runs nothing", err ? err : c);
    free(out); free(err);

    /* notify runs, then flaky fails: the resume fails after a step
     * past the gate had its effect. */
    out = s1 ? flowd_resume(rt, s1, decision, &s2) : NULL;
    err = flowd_last_error_json(rt);
    counts(c, sizeof c);
    check(out == NULL && err && strstr(err, "R101")
          && strcmp(c, "record=0 flaky=1 lookup=0 judge=0 notify=1") == 0,
          "late/resume fails after notify ran", err ? err : c);
    free(out); free(err);

    /* A retry would send notify again. The token is spent instead. */
    out = s1 ? flowd_resume(rt, s1, decision, &s2) : NULL;
    err = flowd_last_error_json(rt);
    counts(c, sizeof c);
    check(out == NULL && err && strstr(err, "R159")
          && strcmp(c, "record=0 flaky=1 lookup=0 judge=0 notify=1") == 0,
          "late/a retry is refused (R159) and repeats nothing", err ? err : c);
    free(out); free(err);

    free(s1); free(s2);
    flowd_destroy(rt);
}

int main(void) {
    rm_rf(ROOT);
    rm_rf(REPLAY);
    test_steps_after_the_gate();
    test_two_gates();
    test_failed_resume_spends_the_token();
    printf("test_resume_after_gate: %s\n", g_fail ? "FAIL" : "PASS");
    return g_fail;
}
