import com.fasterxml.jackson.databind.ObjectMapper;
import com.ruleengine.drools.runtime.RuleExecutor;
import com.ruleengine.script.DictScriptService;
import com.sun.net.httpserver.HttpServer;
import org.kie.api.KieServices;
import java.net.InetSocketAddress;
import java.nio.file.*;
import java.util.*;

public class G01 {
    public static void main(String[] args) throws Exception {
        ObjectMapper json = new ObjectMapper();
        RuleExecutor engine = new RuleExecutor(KieServices.Factory.get(), new DictScriptService(null));
        String drl = new String(Files.readAllBytes(Paths.get("integration/G01.drl")), "UTF-8");
        engine.compileAndCache("HCM-G01", drl);
        HttpServer server = HttpServer.create(new InetSocketAddress("127.0.0.1", 5186), 8);
        server.createContext("/compare", request -> {
            try {
                String origin = request.getRequestHeaders().getFirst("Origin");
                if (origin != null && !Arrays.asList("http://127.0.0.1:5185","http://localhost:5185").contains(origin)) {
                    request.sendResponseHeaders(403,-1); return;
                }
                if (origin != null) request.getResponseHeaders().set("Access-Control-Allow-Origin",origin);
                request.getResponseHeaders().set("Access-Control-Allow-Headers","Content-Type");
                request.getResponseHeaders().set("Access-Control-Allow-Methods","POST");
                if ("OPTIONS".equals(request.getRequestMethod())) {request.sendResponseHeaders(204,-1);return;}
                if (!"POST".equals(request.getRequestMethod())) {request.sendResponseHeaders(405,-1);return;}
                Map<String,Object> facts = json.readValue(request.getRequestBody(), Map.class);
                for (Object value: facts.values()) {
                    if (!(value instanceof Boolean)) {request.sendResponseHeaders(422,-1);return;}
                }
                Collection<?> rows = (Collection<?>)engine.execute("HCM-G01",drl,facts).get("results");
                if (rows.size()!=1) {request.sendResponseHeaders(500,-1);return;}
                byte[] body = json.writeValueAsBytes(Collections.singletonMap("status", rows.iterator().next()));
                request.getResponseHeaders().set("Content-Type","application/json");
                request.sendResponseHeaders(200,body.length);
                request.getResponseBody().write(body);
            } catch (com.fasterxml.jackson.core.JsonProcessingException e) {
                request.sendResponseHeaders(400,-1);
            } finally {request.close();}
        });
        server.start();
    }
}
