package hcm;
import java.util.*;

/** One independent decision per rule, including reasons and missing data. */
public final class Decision extends LinkedHashMap<String,Object> {
    private final Map facts;
    private final List<String> factors = new ArrayList<>();
    public Decision(Map input, String id, Map output) {
        facts=input;
        put("rule_id",id);
        put("triggered_factors",factors);
        put("missing_fields",Collections.emptyList());
        output.put(id,this);
    }
    public boolean yes(String key){return Boolean.TRUE.equals(facts.get(key));}
    public boolean no(String key){return Boolean.FALSE.equals(facts.get(key));}
    public boolean has(String key){return facts.get(key)!=null;}
    public double num(String key){return has(key)?((Number)facts.get(key)).doubleValue():Double.NaN;}
    public String text(String key){return String.valueOf(facts.get(key));}
    public void finish(String status,String summary){put("status",status);put("summary",summary);}
    public void skip(String reason){finish("NOT_APPLICABLE",reason);}
    public void negative(String reason){finish("NO_MATCH",reason);}
    public void hit(String reason){finish("HIT",reason);}
    public void add(String label){factors.add(label);}
    public boolean found(){return !factors.isEmpty();}
    public boolean need(String keys){
        List<String> missing=new ArrayList<>();
        for(String k:keys.split(" ")) if(!has(k)) missing.add(k);
        if(missing.isEmpty()) return false;
        put("missing_fields",missing);
        finish("INSUFFICIENT_DATA","尚缺 "+missing.size()+" 项判定依据");
        return true;
    }
    public boolean eligible(int minAge){
        if(no("confirmed_hcm")) skip("未确诊 HCM");
        else if(need("confirmed_hcm age_years"+(minAge==16?" prior_arrest_vf_unstable_sustained_vt":""))) return false;
        else if(num("age_years")<minAge) skip("年龄不在适用范围");
        else return true;
        return false;
    }
    public boolean adult(){
        if(need("age_years")) return false;
        if(num("age_years")>=18) return true;
        skip("仅适用于成人"); return false;
    }
    public void clues(String keys,String label){
        for(String k:keys.split(" ")) if(yes(k)) add(k);
        if(found()) hit(label);
        else if(!need(keys)) negative("相关线索均明确为否");
    }
    public double peak(String keys){
        double max=-1;
        for(String key:keys.split(" ")) if(has(key)) max=Math.max(max,num(key));
        return max;
    }
    public void score(){
        String tier="OUT_OF_SCOPE";
        Map<String,Object> calc=new LinkedHashMap<>();
        calc.put("risk_5y_percent",null);
        double w=num("max_lv_wall_thickness_mm");
        if(no("confirmed_hcm")) skip("未确诊 HCM");
        else if(yes("prior_arrest_vf_unstable_sustained_vt")){
            skip("已进入二级预防路径"); tier="SECONDARY_PREVENTION_CLASS_I";
        } else if(yes("prior_septal_reduction_therapy")) skip("既往室间隔减容治疗");
        else if(num("age_years")<16){skip("年龄不足 16 岁");tier="PEDIATRIC_USE_RISK_KIDS";}
        else if(need("confirmed_hcm prior_arrest_vf_unstable_sustained_vt prior_septal_reduction_therapy age_years max_lv_wall_thickness_mm left_atrial_diameter_mm resting_lvotg_mmhg scd_family_history holter_nsvt unexplained_syncope_6m")) tier="UNKNOWN";
        else if(w>35 || w<10) {
            skip("室壁厚度超出评分范围");
            if(w>35) calc.put("caveats",Arrays.asList("室壁厚度 >35 mm"));
        } else {
            double g=peak("resting_lvotg_mmhg provoked_lvotg_mmhg");
            double pi=0.15939858*w-0.00294271*(w*w)+0.0259082*num("left_atrial_diameter_mm")
                +0.00446131*g+(yes("scd_family_history")?0.4583082:0)
                +(yes("holter_nsvt")?0.82639195:0)+(yes("unexplained_syncope_6m")?0.71650361:0)
                -0.01799934*num("age_years");
            double risk=1-Math.pow(.998,Math.exp(pi));
            double pct=Math.rint(risk*10000)/100;
            tier=risk>=.06?"HIGH_RISK_GE_6":risk>=.04?"INTERMEDIATE_4_TO_6":"LOW_RISK_LT_4";
            String message="5 年 SCD 风险 "+pct+"% · "+(risk>=.06?"≥6%":risk>=.04?"4% 至 <6%":"<4%");
            calc.put("recommendation",message);
            calc.put("prognostic_index",Math.rint(pi*10000)/10000);
            calc.put("risk_5y_percent",pct);
            calc.put("max_lvotg_used_mmhg",g);
            calc.put("caveats",Collections.emptyList());
            finish(risk>=.04?"HIT":"NO_MATCH",message);
            add(message); add("PI = "+calc.get("prognostic_index"));
        }
        if(!calc.containsKey("recommendation")) calc.put("reason",get("summary"));
        calc.put("status",get("status"));
        calc.put("missing_fields",get("missing_fields"));
        calc.put("tier",tier);
        put("calculator",calc);
    }
}
