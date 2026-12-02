/* tests/api/test_budget_cancel.c
 *
 * Covers two capabilities:
 *   1. flowd_set_budget: a token limit is enforced — a model call that
 *      would push cumulative usage past the limit fails with R161 and
 *      the run returns NULL. The run stops at the model call that
 *      pushed a total past its limit, even its only one: no later step
 *      runs, try/else does not catch it, the error names the limit, and
 *      the manifest counts the tokens and cost that call used. A total
 *      equal to its limit is within budget.
 *   2. flowd_cancel: cooperative cancellation requested from a tool
 *      callback aborts the next binding; the run returns NULL with R160.
 *
 * Exit 0 on success, non-zero on any failed check (run.sh checks the
 * exit code).
 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "flowd.h"

#define SPEND_ROOT "/tmp/flowd-test-budget-stop"

static int g_fail = 0;
static void ok(const char *m)  { printf("  ok   %s\n", m); }
static void bad(const char *m) { printf("  FAIL %s\n", m); g_fail = 1; }

/* Model adapter reporting 10 in + 10 out tokens per call. */
static const char *p_name(void) { return "stub"; }
static int p_supp(const char *m, void *c) { (void)m; (void)c; return 1; }
static void p_inv(const char *model, const char *req,
                  flowd_adapter_response_t *r, void *ctx) {
    (void)model; (void)req; (void)ctx;
    r->response_json = strdup("\"ok\"");
    r->err_msg = NULL;
    r->tokens_in = 10; r->tokens_out = 10; r->cost_cents = 0.0;
}
static const flowd_provider_adapter_t adapter = {
    p_name, p_supp, NULL, NULL, p_inv
};

/* The same, costing 1.5 cents a call. */
static void p_inv_cost(const char *model, const char *req,
                       flowd_adapter_response_t *r, void *ctx) {
    p_inv(model, req, r, ctx);
    r->cost_cents = 1.5;
}
static const flowd_provider_adapter_t cost_adapter = {
    p_name, p_supp, NULL, NULL, p_inv_cost
};

/* One model call, then a mutation that uses its answer. `guarded`
 * wraps the model call in try/else. */
static int n_notify;
static char *t_notify(const char *a, char **e, void *u) {
    (void)a; (void)e; (void)u; n_notify++; return strdup("true");
}
#define ASK_IT "{\"kind\":\"call\",\"tool\":\"ask\",\"args\":[{\"field\":\"q\",\"value\":{\"kind\":\"path\",\"segments\":[\"it\"]}}]}"
#define NOTIFY_A "{\"kind\":\"call\",\"tool\":\"notify\",\"args\":[{\"field\":\"what\",\"value\":{\"kind\":\"path\",\"segments\":[\"a\"]}}]}"
static const char *SPEND_IR =
 "{\"ir_version\":\"1.0\",\"types\":[],"
 "\"tools\":[{\"name\":\"ask\",\"input\":[{\"name\":\"q\",\"type\":\"string\"}],"
   "\"output\":\"string\",\"effect\":{\"level\":\"model\",\"model\":\"m1\"}},"
  "{\"name\":\"notify\",\"input\":[{\"name\":\"what\",\"type\":\"string\"}],"
   "\"output\":\"bool\",\"effect\":{\"level\":\"mutation\"}}],"
 "\"flows\":["
  "{\"name\":\"spend\",\"params\":[{\"name\":\"it\",\"type\":\"string\",\"implicit\":true}],"
   "\"output\":\"bool\",\"bindings\":[{\"name\":\"a\",\"expr\":" ASK_IT "}],"
   "\"return\":" NOTIFY_A "},"
  "{\"name\":\"guarded\",\"params\":[{\"name\":\"it\",\"type\":\"string\",\"implicit\":true}],"
   "\"output\":\"bool\",\"bindings\":[{\"name\":\"a\",\"expr\":{\"kind\":\"try_else\",\"try\":" ASK_IT ","
     "\"else\":{\"kind\":\"literal\",\"value\":\"fallback\",\"type\":\"string\"}}}],"
   "\"return\":" NOTIFY_A "}]}";

/* Run `flow` under the given limits. Returns the run's output (caller
 * frees) and leaves its error in *err and its manifest in *manifest. */
static char *
spend(const flowd_provider_adapter_t *ad, const char *flow,
      uint64_t tokens, double cost, char **err, char **manifest)
{
    *err = NULL; *manifest = NULL;
    flowd_runtime *rt = flowd_load_ir(SPEND_IR);
    if (!rt) return NULL;
    flowd_register_provider(rt, ad);
    flowd_register_tool(rt, "notify", FLOWD_EFFECT_MUTATION, NULL,
                        t_notify, "v1", NULL);
    flowd_set_budget(rt, tokens, cost, 0);
    char *susp = NULL;
    char *out = flowd_run_named(rt, flow, "\"hi\"", SPEND_ROOT, &susp);
    if (out == NULL) *err = flowd_last_error_json(rt);
    char *id = flowd_last_execution_id(rt);
    if (id) {
        char path[512];
        snprintf(path, sizeof path, SPEND_ROOT "/%s/%s/manifest.json", flow, id);
        FILE *f = fopen(path, "rb");
        if (f) {
            char *buf = calloc(1, 8192);
            if (buf) buf[fread(buf, 1, 8191, f)] = '\0';
            fclose(f);
            *manifest = buf;
        }
    }
    free(id); free(susp);
    flowd_destroy(rt);
    return out;
}

static void
expect(int cond, const char *m)
{
    if (cond) ok(m); else bad(m);
}

static void
test_budget_stops_the_run(void)
{
    char *err, *man, *out;

    /* The only model call goes past the token limit: the run stops
     * there, and the mutation after it does not run. */
    n_notify = 0;
    out = spend(&adapter, "spend", 15, 0.0, &err, &man);
    expect(out == NULL && err && strstr(err, "R161") &&
           strstr(err, "20 tokens used, limit 15"),
           "budget/the call that goes past the limit stops the run");
    expect(n_notify == 0, "budget/no step after it runs");
    expect(man && strstr(man, "\"status\": \"failed\"") &&
           strstr(man, "\"tokens_in\": 10, \"tokens_out\": 10"),
           "budget/the manifest counts the tokens that call used");
    free(out); free(err); free(man);

    /* try/else does not catch a spent budget. */
    n_notify = 0;
    out = spend(&adapter, "guarded", 15, 0.0, &err, &man);
    expect(out == NULL && err && strstr(err, "R161") && n_notify == 0,
           "budget/try-else does not catch R161");
    free(out); free(err); free(man);

    /* A total equal to its limit is within budget. */
    n_notify = 0;
    out = spend(&adapter, "spend", 20, 0.0, &err, &man);
    expect(out && strcmp(out, "true") == 0 && n_notify == 1,
           "budget/a total at the limit is within budget");
    free(out); free(err); free(man);

    /* The cost limit works the same way. */
    n_notify = 0;
    out = spend(&cost_adapter, "spend", 0, 1.0, &err, &man);
    expect(out == NULL && err && strstr(err, "R161") &&
           strstr(err, "1.5000 cost_cents used, limit 1.0000") &&
           n_notify == 0,
           "budget/the cost limit stops the run");
    expect(man && strstr(man, "\"cost_cents\": 1.5000"),
           "budget/the manifest counts the cost that call used");
    free(out); free(err); free(man);
}

static const char *BUDGET_IR =
 "{\"ir_version\":\"1.0\",\"types\":[],"
 "\"tools\":[{\"name\":\"ask1\",\"input\":[{\"name\":\"q\",\"type\":\"string\"}],"
   "\"output\":\"string\",\"effect\":{\"level\":\"model\",\"model\":\"m1\"}},"
  "{\"name\":\"ask2\",\"input\":[{\"name\":\"q\",\"type\":\"string\"}],"
   "\"output\":\"string\",\"effect\":{\"level\":\"model\",\"model\":\"m2\"}}],"
 "\"flows\":[{\"name\":\"chat\",\"params\":[{\"name\":\"it\",\"type\":\"string\",\"implicit\":true}],"
   "\"output\":\"string\",\"bindings\":["
     "{\"name\":\"a\",\"expr\":{\"kind\":\"call\",\"tool\":\"ask1\",\"args\":[{\"field\":\"q\",\"value\":{\"kind\":\"path\",\"segments\":[\"it\"]}}]}},"
     "{\"name\":\"b\",\"expr\":{\"kind\":\"call\",\"tool\":\"ask2\",\"args\":[{\"field\":\"q\",\"value\":{\"kind\":\"path\",\"segments\":[\"it\"]}}]}}],"
   "\"return\":{\"kind\":\"path\",\"segments\":[\"b\"]}}]}";

static char *t_cancel(const char *a, char **e, void *u) {
    (void)a; (void)e;
    flowd_cancel((flowd_runtime *)u);   /* cancel mid-run */
    return strdup("true");
}
static char *t_plain(const char *a, char **e, void *u) {
    (void)a; (void)e; (void)u; return strdup("true");
}
static const char *CANCEL_IR =
 "{\"ir_version\":\"1.0\",\"types\":[],"
 "\"tools\":[{\"name\":\"step1\",\"input\":[],\"output\":\"bool\",\"effect\":{\"level\":\"deterministic\"}},"
  "{\"name\":\"step2\",\"input\":[],\"output\":\"bool\",\"effect\":{\"level\":\"deterministic\"}}],"
 "\"flows\":[{\"name\":\"proc\",\"params\":[{\"name\":\"it\",\"type\":\"int\",\"implicit\":true}],"
   "\"output\":\"bool\",\"bindings\":["
     "{\"name\":\"a\",\"expr\":{\"kind\":\"call\",\"tool\":\"step1\",\"args\":[]}},"
     "{\"name\":\"b\",\"expr\":{\"kind\":\"call\",\"tool\":\"step2\",\"args\":[]}}],"
   "\"return\":{\"kind\":\"path\",\"segments\":[\"b\"]}}]}";

int main(void) {
    /* ---- budget ---- */
    flowd_runtime *rt = flowd_load_ir(BUDGET_IR);
    if (!rt) { bad("budget/load"); return 1; }
    flowd_register_provider(rt, &adapter);
    flowd_set_budget(rt, 15, 0.0, 0);   /* call1=20 tokens -> call2 exceeds */
    char *susp = NULL;
    char *out = flowd_run(rt, "\"hi\"", "/tmp/flowd-test-budget", &susp);
    if (out != NULL) { bad("budget/should-have-failed"); free(out); }
    else {
        char *e = flowd_last_error_json(rt);
        /* The budget overrun must surface under its own code (R161),
         * not folded into a generic tool failure (R101). */
        if (e && strstr(e, "R161") && !strstr(e, "R101"))
            ok("budget/R161-on-exceed");
        else bad("budget/error-not-R161");
        free(e);
    }
    flowd_destroy(rt);
    test_budget_stops_the_run();

    /* ---- cancel ---- */
    rt = flowd_load_ir(CANCEL_IR);
    if (!rt) { bad("cancel/load"); return 1; }
    flowd_register_tool(rt, "step1", FLOWD_EFFECT_DETERMINISTIC,
                        "()->bool", t_cancel, "v1", rt);
    flowd_register_tool(rt, "step2", FLOWD_EFFECT_DETERMINISTIC,
                        "()->bool", t_plain, "v1", NULL);
    susp = NULL;
    out = flowd_run(rt, "0", "/tmp/flowd-test-cancel", &susp);
    if (out != NULL) { bad("cancel/should-have-aborted"); free(out); }
    else {
        char *e = flowd_last_error_json(rt);
        if (e && strstr(e, "R160")) ok("cancel/R160-on-cancel");
        else bad("cancel/error-not-R160");
        free(e);
    }
    flowd_destroy(rt);

    if (g_fail) { printf("test_budget_cancel: FAIL\n"); return 1; }
    printf("test_budget_cancel: PASS\n");
    return 0;
}
