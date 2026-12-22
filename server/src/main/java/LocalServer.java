import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.labuk.labukdb.cli.LabukDbCli;
import com.labuk.labukdb.flight.LabukDbFlightProducer;
import org.apache.arrow.flight.Action;
import org.apache.arrow.flight.CallStatus;
import org.apache.arrow.flight.FlightServer;
import org.apache.arrow.flight.Location;
import org.apache.arrow.flight.Result;
import org.apache.arrow.memory.BufferAllocator;
import org.apache.arrow.memory.RootAllocator;

import java.io.ByteArrayOutputStream;
import java.io.PrintStream;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.List;

/**
 * labukDB's Flight server bound to this machine only (the stock app listens on every interface), with labukDB's SQL layer as an
 * action. Read-only: the Lab never writes, merges, compacts or vacuums a table, so those parts of the library's server are left out.
 * labukDB's own Flight producer can still append through DoPut; the Lab never calls it.
 */
public class LocalServer {
    private static final ObjectMapper JSON = new ObjectMapper();

    private static final class Library extends LabukDbFlightProducer {
        private final BufferAllocator allocator;

        Library(BufferAllocator allocator) {
            super(allocator);
            this.allocator = allocator;
        }

        /** "sql", "trace" or "memory", each with a small JSON body. Answers with one block of text. */
        @Override
        public void doAction(CallContext context, Action action, StreamListener<Result> listener) {
            try {
                JsonNode body = JSON.readTree(action.getBody());
                String answer = switch (action.getType()) {
                    case "sql" -> sql(body);
                    case "trace" -> trace(body);
                    case "memory" -> String.valueOf(allocator.getAllocatedMemory());
                    default -> throw new IllegalArgumentException("Unknown action " + action.getType());
                };
                listener.onNext(new Result(answer.getBytes(StandardCharsets.UTF_8)));
                listener.onCompleted();
            } catch (Throwable e) { // an engine bug must reach the caller as an error, not close the server
                e.printStackTrace();
                listener.onError(CallStatus.INTERNAL.withDescription(e.getClass().getSimpleName() + ": " + e.getMessage()).toRuntimeException());
            }
        }

        /** The SQL layer lives in labukDB's command line tool, which prints its rows, so the print-out is what is returned. */
        private static synchronized String sql(JsonNode body) throws Exception {
            List<String> args = new ArrayList<>(List.of("query", "--sql", body.get("sql").asText()));
            if (body.hasNonNull("version")) {
                args.addAll(List.of("--version", body.get("version").asText()));
            }
            PrintStream screen = System.out;
            ByteArrayOutputStream printed = new ByteArrayOutputStream();
            System.setOut(new PrintStream(printed, true, StandardCharsets.UTF_8));
            try {
                LabukDbCli.main(args.toArray(String[]::new));
            } finally {
                System.out.flush();
                System.setOut(screen);
            }
            return printed.toString(StandardCharsets.UTF_8);
        }

        /** The same as "sql", with every step written down. Holds the same lock, so no other query is mixed in. */
        private static synchronized String trace(JsonNode body) throws Exception {
            return Watch.trace(JSON, () -> sql(body));
        }

    }

    public static void main(String[] args) throws Exception {
        int port = Integer.parseInt(args[0]);
        RootAllocator allocator = new RootAllocator();
        FlightServer server = FlightServer.builder(allocator,
                Location.forGrpcInsecure("127.0.0.1", port), new Library(allocator)).build();
        server.start();
        System.out.println("labukdb ready on 127.0.0.1:" + port);
        // Parent closes our stdin when it exits; stop with it.
        while (System.in.read() != -1) { }
        server.close();
        System.exit(0);
    }
}
