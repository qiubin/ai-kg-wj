import com.fasterxml.jackson.databind.*;
import com.fasterxml.jackson.databind.node.*;
import com.ruleengine.drools.runtime.RuleExecutor;
import com.ruleengine.drools.compiler.DrlCompiler;
import com.ruleengine.script.DictScriptService;
import com.sun.net.httpserver.*;
import org.kie.api.KieServices;
import java.net.InetSocketAddress;
import java.nio.file.*;
import java.util.*;
import java.security.MessageDigest;

public class ClinicalServer {
    static final ObjectMapper json=new ObjectMapper();
    static final RuleExecutor engine=new RuleExecutor(KieServices.Factory.get(),new DictScriptService(null));
    static final Map<String,String> compiled=new LinkedHashMap<>();
    static String digest(byte[] content) throws Exception {
        StringBuilder s=new StringBuilder();
        for(byte b:MessageDigest.getInstance("SHA-256").digest(content)) s.append(String.format("%02x",b));
        return s.toString();
    }
    // Rebuild nodes from a small typed allowlist. No user scripts, labels or raw DRL.
    static Map canvas(JsonNode req,Map facts) throws Exception {
        ObjectNode graph=json.createObjectNode();
        ArrayNode nodes=graph.putArray("nodes"), edges=graph.putArray("edges");
        nodes.addObject().put("id","s").put("type","start");
        if(req.has("tree")){
            nodes.addObject().put("id","r").put("type","result");
            addTree(req.required("tree"),"r",nodes,edges,0);
        } else {
            JsonNode items=req.path("items");
            String gate=req.path("gate").asText();
            if(!gate.matches("and|or") || !items.isArray() || items.size()<1 || items.size()>16) throw new IllegalArgumentException();
            nodes.addObject().put("id","g").put("type",gate);
            nodes.addObject().put("id","r").put("type","result");
            edges.addObject().put("source","g").put("target","r");
            int n=0;
            for(JsonNode item:items){
                String k=item.path("field").asText(), op=item.path("operator").asText(), v=item.path("value").asText();
                if(!k.matches("[a-z][a-z0-9_]{0,90}") || !op.matches("==|!=|>=|<=|>|<") ||
                   !(v.matches("-?[0-9]{1,9}(\\.[0-9]{1,10})?") || (op.matches("==|!=") && v.matches("[a-z_][a-z0-9_]{0,50}"))))
                    throw new IllegalArgumentException();
                String id="c"+(++n);
                nodes.addObject().put("type","condition").put("id",id).putObject("data").putObject("conditionConfig").put("field",k).put("operator",op).put("value",v);
                edges.addObject().put("source","s").put("target",id);
                edges.addObject().put("source",id).put("target","g");
            }
        }
        String code="C"+digest(json.writeValueAsBytes(graph));
        if(!compiled.containsKey(code)){
            if(compiled.size()>=128){
                String oldest=compiled.keySet().iterator().next();
                engine.evict(oldest);
                compiled.remove(oldest);
            }
            String source=new DrlCompiler(json).compile(code,graph);
            engine.compileAndCache(code,source);
            compiled.put(code,source);
        }
        Map<String,Object> reply=new HashMap<>();
        reply.put("canvas",graph);reply.put("version",code);reply.put("drl",compiled.get(code));
        reply.put("matched",engine.execute(code,compiled.get(code),facts).get("matched"));
        return reply;
    }
    static void addTree(JsonNode item,String parent,ArrayNode nodes,ArrayNode edges,int depth){
        if(depth>8 || nodes.size()>=130) throw new IllegalArgumentException();
        String id="n"+nodes.size();
        if(item.has("children")){
            String gate=item.path("gate").asText();
            JsonNode children=item.path("children");
            if(!gate.matches("and|or") || !children.isArray() || children.size()<1 || children.size()>32)
                throw new IllegalArgumentException();
            nodes.addObject().put("id",id).put("type",gate);
            for(JsonNode child:children) addTree(child,id,nodes,edges,depth+1);
        } else {
            String k=item.path("field").asText(), op=item.path("operator").asText(), v=item.path("value").asText();
            if(!k.matches("[a-z][a-z0-9_]{0,90}") || !op.matches("==|!=|>=|<=|>|<") ||
               !(v.matches("-?[0-9]{1,9}(\\.[0-9]{1,10})?") || (op.matches("==|!=") && v.matches("[a-z_][a-z0-9_]{0,50}"))))
                throw new IllegalArgumentException();
            nodes.addObject().put("type","condition").put("id",id).putObject("data").putObject("conditionConfig")
                .put("field",k).put("operator",op).put("value",v);
            edges.addObject().put("source","s").put("target",id);
        }
        edges.addObject().put("source",id).put("target",parent);
    }
    static void send(HttpExchange ex,int status,Object body) throws Exception {
        byte[] bytes=json.writeValueAsBytes(body);
        ex.getResponseHeaders().set("Content-Type","application/json");
        ex.sendResponseHeaders(status,bytes.length);
        ex.getResponseBody().write(bytes);
    }
    public static void main(String[] args) throws Exception {
        byte[] bytes=Files.readAllBytes(Paths.get("integration/HCM.drl"));
        String drl=new String(bytes,"UTF-8");
        String version=digest(bytes)+digest(Files.readAllBytes(Paths.get("integration/hcm/Decision.java")));
        engine.compileAndCache("HCM",drl);
        HttpServer server=HttpServer.create(new InetSocketAddress("127.0.0.1",5187),32);
        server.createContext("/",ex->{
            try{
                if(!"POST".equals(ex.getRequestMethod()) || ex.getRequestHeaders().getFirst("Origin")!=null ||
                   !"application/json".equals(ex.getRequestHeaders().getFirst("Content-Type"))) {
                    ex.sendResponseHeaders(403,-1);return;
                }
                int len=Integer.parseInt(ex.getRequestHeaders().getFirst("Content-Length"));
                if(len<1 || len>65536) throw new IllegalArgumentException();
                JsonNode req=json.readTree(ex.getRequestBody());
                Map<String,Object> facts=json.convertValue(req.required("facts"),Map.class);
                for(String k:facts.keySet()) if(!k.matches("[a-z][a-z0-9_]*")) throw new IllegalArgumentException();
                if("/canvas".equals(ex.getRequestURI().getPath())){send(ex,200,canvas(req,facts));return;}
                for(JsonNode id:req.required("enabled")){
                    if(!id.asText().matches("HCM-G(0[1-9]|1[0-5])|SCD")) throw new IllegalArgumentException();
                    facts.put(id.asText(),true);
                }
                Map<String,Object> out=new HashMap<>();
                out.put("version",version);
                out.put("results",engine.execute("HCM",drl,facts).get("results"));
                send(ex,200,out);
            } catch(Exception e){
                System.err.println(e.getClass().getSimpleName());
                ex.sendResponseHeaders(e instanceof IllegalArgumentException?422:500,-1);
            } finally {ex.close();}
        });
        server.start();
    }
}
