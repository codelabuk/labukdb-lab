import com.fasterxml.jackson.databind.ObjectMapper;
import net.bytebuddy.agent.builder.AgentBuilder;
import net.bytebuddy.asm.Advice;
import org.apache.arrow.memory.BufferAllocator;
import org.apache.arrow.vector.FieldVector;
import org.apache.arrow.vector.VectorSchemaRoot;

import java.lang.instrument.Instrumentation;
import java.lang.reflect.RecordComponent;
import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.Collection;
import java.util.IdentityHashMap;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

import static net.bytebuddy.matcher.ElementMatchers.nameContains;
import static net.bytebuddy.matcher.ElementMatchers.named;
import static net.bytebuddy.matcher.ElementMatchers.nameStartsWith;
import static net.bytebuddy.matcher.ElementMatchers.not;
import static net.bytebuddy.matcher.ElementMatchers.returns;
import static net.bytebuddy.matcher.ElementMatchers.takesArguments;

/**
 * Writes down what labukDB does while it answers one query, without any change to labukDB: which operator ran, when, on which
 * Arrow tables, and from where in the code. Any method of its execution package that returns a table is seen, so new operators
 * show up by themselves. It does nothing until a query is traced.
 *
 * The Lab runs labukDB's own Flight server (LabukDbServerApp) with this agent attached. labukDB's actions and replies are left as they
 * are; the agent only adds two actions of its own, named "lab." so they cannot be mistaken for labukDB's:
 * <ul>
 *   <li>"lab.trace": runs SQL through labukDB's own LabukDbCli.runSql, the same call as labukDB's "sql" action, and answers with what
 *       was seen, the result as labukDB's SqlResult JSON under "answer".</li>
 *   <li>"lab.error": the class and message of the last exception thrown out of LabukDbCli.runSql. labukDB's server sends an
 *       IllegalArgumentException or IllegalStateException as INVALID_ARGUMENT with the message alone, so the Lab asks for the class here
 *       to tell a refusal from a crash.</li>
 * </ul>
 * With the agent argument "stdin" the server also stops when its standard input closes, so it never outlives the Lab that started it.
 */
public class Watch {
    private static final String ROOT = "org.apache.arrow.vector.VectorSchemaRoot", CORE = "com.labuk.labukdb.core.", CLI = "com.labuk.labukdb.cli.QueryCommand";
    private static final int MOST = 3000;

    public static final class Step {
        int id;
        Integer parent;
        String type, method, thread, error;
        long start, end;
        List<Integer> in = new ArrayList<>();
        Integer out;
        long rowsIn, rowsOut = -1, bytesOut, held;
        List<String> called, given = new ArrayList<>();
        BufferAllocator allocator;
    }

    private static volatile boolean on;
    private static final List<Step> steps = new ArrayList<>();
    private static final List<Object> plans = new ArrayList<>(), scans = new ArrayList<>();
    private static final IdentityHashMap<Object, Integer> tables = new IdentityHashMap<>();
    private static final ThreadLocal<ArrayDeque<Step>> stack = ThreadLocal.withInitial(ArrayDeque::new);
    private static ArrayDeque<Step> caller;
    private static long began, peak;
    public static volatile String lastError; // public: the advice is copied into labukDB's class, which reads it from there
    private static final ObjectMapper JSON = new ObjectMapper();

    public static void premain(String args, Instrumentation jvm) {
        if ("stdin".equals(args)) {
            Thread stdin = new Thread(() -> {
                try {
                    while (System.in.read() != -1) { }
                } catch (Exception ignored) { }
                System.exit(0); // labukDB's own shutdown hook closes the server
            }, "lab-stdin");
            stdin.setDaemon(true);
            stdin.start();
        }
        new AgentBuilder.Default()
                .type(named("com.labuk.labukdb.serverapp.MaintenanceFlightProducer"))
                .transform((b, t, l, m, d) -> b.visit(Advice.to(Actions.class).on(named("doAction"))))
                .type(named("com.labuk.labukdb.cli.LabukDbCli"))
                .transform((b, t, l, m, d) -> b.visit(Advice.to(Failed.class).on(named("runSql").and(takesArguments(2)))))
                .type(nameStartsWith(CORE + "execution.").and(not(nameContains("$"))))
                .transform((b, t, l, m, d) -> b.visit(Advice.to(Around.class).on(returns(named(ROOT)))))
                .type(named(CORE + "decode.ParquetToArrowReader"))
                .transform((b, t, l, m, d) -> b.visit(Advice.to(Around.class).on(named("read"))))
                .type(named(CLI))
                .transform((b, t, l, m, d) -> b.visit(Advice.to(Around.class).on(returns(named(ROOT)).and(not(named("buildLateralRowBatch"))).or(named("printRows")))))
                .type(named(CORE + "query.SqlQueryTranslator"))
                .transform((b, t, l, m, d) -> b.visit(Advice.to(Around.class).on(named("translateAny"))))
                .type(named(CORE + "logical.RuleBasedOptimizer"))
                .transform((b, t, l, m, d) -> b.visit(Advice.to(Around.class).on(named("optimize"))))
                .type(named(CORE + "logical.LogicalPlanExecutor"))
                .transform((b, t, l, m, d) -> b.visit(Advice.to(Around.class).on(named("resolve").or(named("resolveJoin")))))
                .installOn(jvm);
    }

    /** The agent's own "lab." actions; every other action goes to labukDB unchanged. */
    public static class Actions {
        @Advice.OnMethodEnter(skipOn = Advice.OnNonDefaultValue.class)
        public static boolean enter(@Advice.Argument(1) Object action, @Advice.Argument(2) Object listener) {
            return Watch.action(action, listener);
        }
    }

    /** Notes the exception, if any, that LabukDbCli.runSql throws. Changes nothing. */
    public static class Failed {
        @Advice.OnMethodExit(onThrowable = Throwable.class)
        public static void exit(@Advice.Thrown Throwable error) {
            Watch.lastError = error == null ? null : error.getClass().getSimpleName() + ": " + error.getMessage();
        }
    }

    @SuppressWarnings("unchecked")
    public static boolean action(Object a, Object l) {
        org.apache.arrow.flight.Action action = (org.apache.arrow.flight.Action) a;
        if (!action.getType().startsWith("lab.")) {
            lastError = null; // so "lab.error" never reports a failure from an earlier action
            return false;
        }
        var listener = (org.apache.arrow.flight.FlightProducer.StreamListener<org.apache.arrow.flight.Result>) l;
        try {
            String answer = switch (action.getType()) {
                case "lab.trace" -> {
                    var body = JSON.readTree(action.getBody());
                    String sql = body.get("sql").asText();
                    Long version = body.hasNonNull("version") ? body.get("version").asLong() : null;
                    synchronized (Watch.class) {
                        yield trace(JSON, () -> JSON.writeValueAsString(com.labuk.labukdb.cli.LabukDbCli.runSql(sql, version)));
                    }
                }
                case "lab.error" -> JSON.writeValueAsString(java.util.Collections.singletonMap("error", lastError));
                default -> throw new IllegalArgumentException("Unknown Lab action " + action.getType());
            };
            listener.onNext(new org.apache.arrow.flight.Result(answer.getBytes(java.nio.charset.StandardCharsets.UTF_8)));
            listener.onCompleted();
        } catch (Throwable e) {
            listener.onError(org.apache.arrow.flight.CallStatus.INTERNAL.withDescription(e.getClass().getSimpleName() + ": " + e.getMessage()).toRuntimeException());
        }
        return true;
    }

    public static class Around {
        @Advice.OnMethodEnter
        public static Object enter(@Advice.Origin("#t") String type, @Advice.Origin("#m") String method, @Advice.AllArguments Object[] args) {
            return Watch.enter(type, method, args);
        }

        @Advice.OnMethodExit(onThrowable = Throwable.class)
        public static void exit(@Advice.Enter Object step, @Advice.AllArguments Object[] args,
                                @Advice.Return(typing = net.bytebuddy.implementation.bytecode.assign.Assigner.Typing.DYNAMIC) Object result, @Advice.Thrown Throwable error) {
            if (step != null) {
                Watch.exit(step, args, result, error);
            }
        }
    }

    /** Runs one query and returns everything seen as JSON. Only one query is traced at a time; the caller holds the lock. */
    static String trace(ObjectMapper json, java.util.concurrent.Callable<String> query) throws Exception {
        Map<String, Object> out = new LinkedHashMap<>();
        synchronized (steps) {
            steps.clear();
            plans.clear();
            scans.clear();
            tables.clear();
            peak = 0;
            caller = stack.get();
            caller.clear();
            began = System.nanoTime();
            on = true;
        }
        try {
            out.put("answer", query.call());
        } catch (Throwable e) {
            out.put("error", e.getClass().getSimpleName() + ": " + e.getMessage());
        }
        long end = System.nanoTime();
        on = false;
        synchronized (steps) {
            out.put("ms", (end - began) / 1e6);
            out.put("peak", peak);
            out.put("plans", new ArrayList<>(plans));
            out.put("scans", new ArrayList<>(scans));
            out.put("steps", steps.stream().map(Watch::show).toList());
            String text = json.writeValueAsString(out);
            steps.clear();
            tables.clear();
            return text;
        }
    }

    private static Map<String, Object> show(Step s) {
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("id", s.id);
        m.put("parent", s.parent);
        m.put("type", s.type.substring(s.type.lastIndexOf('.') + 1));
        m.put("method", s.method);
        m.put("start", (s.start - began) / 1e6);
        m.put("end", ((s.end == 0 ? System.nanoTime() : s.end) - began) / 1e6);
        m.put("in", s.in);
        m.put("out", s.out);
        m.put("rowsIn", s.rowsIn);
        m.put("rowsOut", s.rowsOut);
        m.put("bytesOut", s.bytesOut);
        m.put("held", s.held);
        m.put("given", s.given);
        m.put("called", s.called);
        m.put("error", s.error);
        return m;
    }

    public static Object enter(String type, String method, Object[] args) {
        if (!on) {
            return null;
        }
        try {
            Step s = new Step();
            s.type = type;
            s.method = method;
            s.called = StackWalker.getInstance().walk(f -> f.filter(x -> x.getClassName().startsWith("com.labuk.labukdb.") && !x.getMethodName().equals("main")).limit(12)
                    .map(x -> x.getClassName().substring(x.getClassName().lastIndexOf('.') + 1) + "." + x.getMethodName().replaceAll("^lambda\\$(.+)\\$\\d+$", "$1") + ":" + x.getLineNumber()).toList());
            synchronized (steps) {
                if (steps.size() >= MOST) {
                    return null;
                }
                for (Object a : args) {
                    if (a instanceof VectorSchemaRoot r) {
                        takes(s, r);
                    } else if (a instanceof Collection<?> c && c.stream().anyMatch(x -> x instanceof VectorSchemaRoot)) {
                        c.forEach(x -> takes(s, (VectorSchemaRoot) x));
                    } else if (a instanceof BufferAllocator b) {
                        s.allocator = b;
                    } else if (a != null && !(type.endsWith("LogicalPlanExecutor") || type.endsWith("RuleBasedOptimizer") || method.equals("translateAny"))) {
                        String text = String.valueOf(a);
                        s.given.add(text.length() > 300 ? text.substring(0, 300) + "…" : text);
                    }
                }
                ArrayDeque<Step> mine = stack.get();
                Step above = mine.peek() != null ? mine.peek() : caller.peek(); // work on a pool thread belongs to what the query is doing
                s.parent = above == null ? null : above.id;
                s.id = steps.size();
                steps.add(s);
                mine.push(s);
            }
            s.start = System.nanoTime();
            return s;
        } catch (Throwable e) { // watching must never change what a query does
            return null;
        }
    }

    public static void exit(Object step, Object[] args, Object result, Throwable error) {
        long now = System.nanoTime();
        Step s = (Step) step;
        try {
            synchronized (steps) {
                s.end = now;
                stack.get().remove(s);
                if (error != null) {
                    s.error = error.getClass().getSimpleName() + ": " + error.getMessage();
                }
                if (s.allocator != null) {
                    s.held = s.allocator.getAllocatedMemory();
                    peak = Math.max(peak, s.allocator.getPeakMemoryAllocation());
                }
                if (result instanceof VectorSchemaRoot r) {
                    s.out = number(r);
                    s.rowsOut = r.getRowCount();
                    for (FieldVector v : r.getFieldVectors()) {
                        s.bytesOut += v.getBufferSize();
                    }
                } else if (s.method.equals("optimize") && error == null) {
                    plans.add(Map.of("before", tree(args[0]), "after", tree(result)));
                } else if (s.method.equals("resolve") && error == null) {
                    scans.add(scan(result));
                } else if (s.method.equals("resolveJoin") && error == null) {
                    scans.add(scan(get(result, "base")));
                    for (Object x : (List<?>) get(result, "steps")) {
                        scans.add(scan(get(x, "table")));
                    }
                }
            }
        } catch (Throwable e) {
            // see enter
        }
    }

    private static void takes(Step s, VectorSchemaRoot r) {
        s.in.add(number(r));
        s.rowsIn += r.getRowCount();
    }

    private static int number(Object table) {
        return tables.computeIfAbsent(table, t -> tables.size());
    }

    private static Object get(Object record, String part) throws Exception {
        var m = record.getClass().getMethod(part);
        m.setAccessible(true);
        return m.invoke(record);
    }

    private static Map<String, Object> scan(Object resolved) throws Exception {
        List<?> files = (List<?>) get(resolved, "files");
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("read", files.size());
        m.put("skipped", get(resolved, "filesSkipped"));
        m.put("total", get(resolved, "totalFilesInSnapshot"));
        m.put("bytes", get(resolved, "totalBytes"));
        m.put("guess", get(resolved, "estimatedRowCount"));
        m.put("first", files.isEmpty() ? null : String.valueOf(get(files.get(0), "dataFile")));
        return m;
    }

    /** A logical plan as nested maps. Its nodes are records, so new kinds of node need nothing here. */
    private static Map<String, Object> tree(Object node) throws Exception {
        Map<String, Object> m = new LinkedHashMap<>();
        List<Object> below = new ArrayList<>();
        Map<String, String> about = new LinkedHashMap<>();
        m.put("name", node.getClass().getSimpleName());
        for (RecordComponent c : node.getClass().getRecordComponents()) {
            c.getAccessor().setAccessible(true);
            Object v = c.getAccessor().invoke(node);
            boolean plan = false;
            for (Class<?> i : v == null ? new Class<?>[0] : v.getClass().getInterfaces()) {
                plan |= i.getSimpleName().equals("LogicalPlan");
            }
            if (plan) {
                below.add(tree(v));
            } else if (v != null && !(v instanceof Collection<?> l && l.isEmpty())) {
                about.put(c.getName(), String.valueOf(v));
            }
        }
        m.put("about", about);
        m.put("below", below);
        return m;
    }
}
