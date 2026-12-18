use serde_json::{Value as V, json};
use std::{env, fs, process};
fn text(v: &V) -> &str {
    v["result"]["content"][0]["text"].as_str().unwrap_or("")
}
fn error(v: &V) -> bool {
    v.is_null() || v.get("error").is_some() || v["result"]["isError"] == true
}
fn structured(v: &V) -> &V {
    &v["result"]["structuredContent"]
}
fn denial(v: &V) -> bool {
    text(v).contains("does not authorize")
        || text(v).contains("writable fixture was not explicitly selected")
}
fn invalid(v: &V) -> bool {
    if v.get("error").is_some() {
        v["error"]["code"] == -32602
    } else {
        v["result"]["isError"] == true
    }
}
fn permitted(p: &V, mode: &str) -> bool {
    let full = matches!(mode, "writable" | "full_read_only");
    let writable = mode == "writable";
    match p["access"].as_str().unwrap_or("") {
        "ReadOnly" | "Backup" => true,
        "ProjectAttach" | "FixtureWrite" => writable,
        "Full" => full && (p["write"] != true || writable),
        _ => false,
    }
}
fn denied(v: &V, n: &str, inv: &V, cat: &V) -> bool {
    denial(v)
        || v["error"]["message"]
            == "this connection does not authorize the requested write operation"
        || (text(v) == format!("Error executing tool {n}")
            && !inv.is_null()
            && (v.get("result") == inv.get("result")
                || (cat[n]["required"].is_null()
                    && inv["error"]["message"] == "invalid parameters for tools/call")))
}
fn functional(
    v: &V,
    n: &str,
    perm: bool,
    inv: &V,
    missing: &V,
    policy: &V,
    cat: &V,
) -> &'static str {
    if !perm {
        return if denied(v, n, inv, cat) {
            "EXPECTED_DENIAL"
        } else {
            "FAIL"
        };
    }
    if v.is_null() || v.get("error").is_some() || denial(v) {
        return "FAIL";
    }
    if text(v).contains("unavailable in Rust Core") || text(v).contains("unsupported") {
        return "UNIMPLEMENTED";
    }
    if structured(v)["status"] == "unavailable" {
        return "BLOCKED";
    }
    if error(v) {
        let dep = &policy[n]["dependency"];
        return if !dep.is_null()
            && missing.as_array().is_some_and(|a| a.contains(dep))
            && text(v) == format!("Error executing tool {n}")
        {
            "BLOCKED"
        } else {
            "FAIL"
        };
    }
    if n == "infrastructure_execute" && structured(v)["run_id"] != "previous-run" {
        return "FAIL";
    }
    "PASS"
}
fn persisted(n: &str, pc: &V) -> bool {
    if error(&pc["write"]) || error(&pc["readback"]) {
        return false;
    }
    let w = structured(&pc["write"]);
    let r = structured(&pc["readback"]);
    let rows = r["result"].as_array().cloned().unwrap_or_default();
    if n.starts_with("dev_task_") {
        return rows.iter().any(|x| {
            ["id", "status", "title"]
                .iter()
                .all(|k| x[*k] == w["task"][*k])
        });
    }
    match n {
        "workspace_rename" => rows
            .iter()
            .any(|x| x["id"] == w["id"] && x["name"] == w["name"]),
        "workspace_unregister" => {
            r.get("result").is_some() && rows.iter().all(|x| x["id"] != w["id"])
        }
        "codebase_index" => r["fresh"] == true && r["receipt"] == *w,
        "openspec_create_change" => r["changes"]
            .as_array()
            .is_some_and(|a| a.contains(&json!("parity-change"))),
        _ => false,
    }
}
fn main() {
    let cat: V = serde_json::from_str(include_str!(
        "../../tests/qualification/parity_catalog.json"
    ))
    .unwrap();
    let policy: V =
        serde_json::from_str(include_str!("../../tests/qualification/parity_policy.json")).unwrap();
    let raw: V = serde_json::from_slice(
        &fs::read(env::var("PARITY_RAW").unwrap_or("/tmp/parity_raw.json".into())).unwrap(),
    )
    .unwrap();
    let mut out = json!({});
    for mode in [
        "read_only",
        "full_read_only",
        "workspace_read_only",
        "writable",
    ] {
        let e = &raw[mode];
        let live = &e["catalog"]["result"]["tools"];
        let catok = live.as_array().is_some_and(|a| {
            a.len() == cat.as_object().unwrap().len()
                && a.iter().all(|t| {
                    t["name"]
                        .as_str()
                        .is_some_and(|n| cat.get(n) == t.get("inputSchema"))
                })
        });
        let e2 = &e["e2e"];
        let task = &structured(&e2["create"])["task"]["id"];
        let eok = structured(&e2["session"])["session_id"]
            .as_str()
            .is_some_and(|s| !s.is_empty())
            && !task.is_null()
            && structured(&e2["search"])["result"]
                .as_array()
                .is_some_and(|a| a.iter().any(|r| r["id"] == *task));
        for (n, _) in cat.as_object().unwrap() {
            let t = &e["tools"][n];
            let v = &t["valid"];
            let inv = &t["invalid"];
            let perm = permitted(&policy[n], mode);
            let f = functional(v, n, perm, inv, &e["missing"], &policy, &cat);
            let restored = functional(&t["recovery"], n, perm, inv, &e["missing"], &policy, &cat);
            let schema = if !perm && f == "EXPECTED_DENIAL" {
                "N/A"
            } else if !v.is_null() && v["error"]["code"] != -32602 && invalid(inv) {
                "PASS"
            } else {
                "FAIL"
            };
            let pc = &e["persistence"][n];
            let persistence = if pc.is_null() {
                "N/A"
            } else if restored == "BLOCKED" {
                "BLOCKED"
            } else if persisted(n, pc) {
                "PASS"
            } else {
                "FAIL"
            };
            let cell = json!({"catalog":if catok{"PASS"}else{"FAIL"},"schema":schema,"permission":if perm {if v.is_null() || denial(v) {"FAIL"}else{"PASS"}}else{f},"functional":f,"recovery":if invalid(inv){restored}else{"FAIL"},"end_to_end":if mode=="writable" && matches!(n.as_str(),"dev_session_open"|"dev_task_create"|"dev_task_search"){if eok{"PASS"}else{"FAIL"}}else{"N/A"},"persistence":persistence});
            out[n][mode] = cell;
        }
    }
    let dest = env::var("PARITY_MATRIX").unwrap_or_else(|_| {
        eprintln!("PARITY_MATRIX required");
        process::exit(2)
    });
    out.sort_all_objects();
    let mut bytes = Vec::new();
    let formatter = serde_json::ser::PrettyFormatter::with_indent(b" ");
    let mut serializer = serde_json::Serializer::with_formatter(&mut bytes, formatter);
    serde::Serialize::serialize(&out, &mut serializer).unwrap();
    fs::write(dest, bytes).unwrap();
}
