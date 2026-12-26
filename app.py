"""Streamlit UI: chat with the agent, inspect the execution trace, approve or reject proposed actions, and edit
scenario data to rerun without changing any agent logic.

    streamlit run app.py
"""
from __future__ import annotations

import csv
import io
import shutil
import tempfile
from pathlib import Path

import pandas as pd
import streamlit as st

from agent.actions import ApprovalGate
from agent.config import AgentConfig
from agent.orchestrator import SupplyAgent
from data_access import SCENARIOS_DIR, Scenario
from data_access.loader import TABLES
from governance import load_policy

SAMPLE_Q = ("Which orders are at risk in the next 72 hours? Can we fulfil them by transferring inventory, "
            "rescheduling work or using an alternate supplier?")
EDITABLE = ["orders", "shipments", "inventory", "capacity", "suppliers"]

st.set_page_config(page_title="Supply disruption agent", layout="wide")
POLICY = load_policy()


# ---------------------------------------------------------------------------------------------------------------
def scenario_names() -> list[str]:
    return sorted(p.name for p in SCENARIOS_DIR.iterdir() if (p / "scenario.json").exists())


def new_session(path: Path, faults: dict[str, str], user_id: str) -> None:
    st.session_state.gate = ApprovalGate(policy=POLICY)
    st.session_state.agent = SupplyAgent(Scenario(path, faults=faults), gate=st.session_state.gate,
                                         user=POLICY.user(user_id))
    st.session_state.history = []
    st.session_state.path = str(path)
    st.session_state.faults = faults
    st.session_state.user_id = user_id


def read_csv(path: Path) -> pd.DataFrame:
    return pd.read_csv(path, dtype=str, keep_default_na=False) if path.exists() else pd.DataFrame()


# ---- sidebar: scenario, faults, session ---------------------------------------------------------------------
cfg = AgentConfig()
with st.sidebar:
    st.header("Signed in as")
    uids = list(POLICY.users)
    user_id = st.selectbox("User (simulated identity)", uids, index=uids.index(POLICY.default_user_id),
                           format_func=lambda u: POLICY.users[u].display_name)
    me = POLICY.user(user_id)
    st.caption(f"Sites: {', '.join(sorted(me.sites))} · queue actions: {'yes' if me.can_propose else 'no'} · "
               f"approve: {('up to ' + format(me.approval_limit, ',.0f') if me.approval_limit is not None else 'no limit') if me.can_approve else 'no'}")
    st.header("Scenario")
    names = scenario_names()
    choice = st.selectbox("Data set", names, index=names.index("baseline"))
    scen_path = SCENARIOS_DIR / choice
    meta = Scenario(scen_path).meta
    st.caption(meta.description)
    st.caption(f"As of {meta.as_of:%Y-%m-%d %H:%M} UTC · horizon {meta.policy.horizon_hours:g} h · "
               f"budget {meta.policy.expedite_budget:,.0f} {meta.policy.currency}")
    down = st.multiselect("Simulate unavailable sources", list(TABLES), help="Fault injection for the failure demo")
    faults = {t: "unavailable" for t in down}
    if ("agent" not in st.session_state or st.session_state.get("choice") != choice
            or st.session_state.get("faults") != faults and not st.session_state.get("custom")):
        st.session_state.choice, st.session_state.custom = choice, False
        new_session(scen_path, faults, user_id)
    elif st.session_state.get("user_id") != user_id:  # a different user means a different data scope
        new_session(Path(st.session_state.path), faults, user_id)
    if st.button("New conversation"):
        new_session(Path(st.session_state.path), faults, user_id)
    st.divider()
    st.caption(f"Model `{cfg.model}` · effort `{cfg.effort}` · max {cfg.max_steps} steps")
    if st.session_state.get("custom"):
        st.info("Running on edited data (see the Data tab).")

agent: SupplyAgent = st.session_state.agent
gate: ApprovalGate = st.session_state.gate

tab_chat, tab_trace, tab_actions, tab_data = st.tabs(["Chat", "Execution trace", "Actions", "Data"])

# ---- chat -------------------------------------------------------------------------------------------------------
with tab_chat:
    for turn in st.session_state.history:
        with st.chat_message(turn["role"]):
            st.markdown(turn["text"])
            if turn.get("meta"):
                st.caption(turn["meta"])
    if not st.session_state.history and st.button("Ask the sample question"):
        st.session_state.pending_q = SAMPLE_Q
    q = st.chat_input("Ask about the disruption") or st.session_state.pop("pending_q", None)
    if q:
        st.session_state.history.append({"role": "user", "text": q})
        with st.spinner("Investigating..."):
            res = agent.ask(q)
        ok, total = res.trace.tool_success_rate()
        st.session_state.history.append({
            "role": "assistant", "text": res.answer, "trace": res.trace,
            "meta": f"{total} tool calls ({ok}/{total} succeeded) · {res.latency_ms / 1000:.1f} s · stop: {res.stop}"
                    + (f" · {len(res.pending_actions)} action(s) awaiting approval" if res.pending_actions else "")})
        st.rerun()

# ---- trace ------------------------------------------------------------------------------------------------------
with tab_trace:
    turns = [t for t in st.session_state.history if t.get("trace")]
    if not turns:
        st.write("Ask a question to see the agent's plan, tool calls and guardrail decisions here.")
    for n, turn in reversed(list(enumerate(turns, start=1))):
        tr = turn["trace"]
        st.subheader(f"Turn {n}")
        rows = [{"step": e.step, "kind": e.kind, "name": e.name, "status": e.status, "ms": e.latency_ms}
                for e in tr.events]
        st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")
        for e in tr.events:
            if e.kind == "llm_call" and e.output and e.output.get("thinking_summary"):
                with st.expander(f"Step {e.step} reasoning summary"):
                    st.write(e.output["thinking_summary"])
            elif e.kind == "tool_call":
                with st.expander(f"Step {e.step} · {e.name} · {e.status}"):
                    st.markdown("**Input**")
                    st.json(e.input or {})
                    st.markdown("**Output**")
                    st.json(e.output if isinstance(e.output, dict) else {"error": e.output}, expanded=False)
            elif e.kind == "guardrail":
                st.warning(f"Guardrail {e.name}: {e.status}. {e.detail}")

# ---- actions: the only place an action can be approved ----------------------------------------------------------
with tab_actions:
    if not gate.actions:
        st.write("No actions proposed yet. The agent can only propose; approving and executing happens here.")
    else:
        approver_id = st.selectbox("Approve as", uids, index=uids.index(user_id),
                                   format_func=lambda u: POLICY.users[u].display_name,
                                   help="Approval rights come from governance/policy.json: role, sites and limit.")
        approver = POLICY.user(approver_id)
    if st.session_state.get("denied"):
        st.error(f"Approval denied: {st.session_state.pop('denied')}")
    for aid, pa in reversed(list(gate.actions.items())):
        with st.container(border=True):
            st.markdown(f"**{aid}** · plan `{pa.plan_name}` · cost {pa.plan['cost']:,.2f} · status **{pa.status}**")
            st.caption(f"Proposed by {pa.proposed_by}" + (f" · decided by {pa.decided_by}"
                       + (f" under rule {pa.decision_rule}" if pa.decision_rule else "") if pa.decided_by else ""))
            st.dataframe(pd.DataFrame(pa.plan["actions"]), hide_index=True, width="stretch")
            if pa.status == "AWAITING_APPROVAL":
                c1, c2, c3 = st.columns(3)
                if c1.button("Approve and execute", key=f"ok-{aid}", type="primary"):
                    try:
                        token = gate.approve(aid, approver=approver)
                        gate.execute(aid, token)
                    except PermissionError as e:
                        st.session_state.denied = str(e)
                    st.rerun()
                if c2.button("Reject", key=f"no-{aid}"):
                    gate.reject(aid, approver=approver)
                    st.rerun()
                if c3.button("Try to execute without approval", key=f"try-{aid}"):
                    st.error(gate.execute(aid, token=None)["reason"])
            if pa.simulated_documents:
                st.success("Executed (simulated). Documents created:")
                st.dataframe(pd.DataFrame(pa.simulated_documents), hide_index=True, width="stretch")
    if gate.audit:
        with st.expander("Approval audit log (hash-chained)"):
            ok, msg = gate.verify_audit()
            (st.success if ok else st.error)(f"Integrity check: {msg}")
            st.dataframe(pd.DataFrame(gate.audit), hide_index=True, width="stretch")

# ---- data: view and edit inputs, rerun with the same agent logic ------------------------------------------------
with tab_data:
    if me.role != "ops_manager":
        st.info("The data editor shows raw files for every site, so it is limited to the operations manager.")
    else:
        base = Path(st.session_state.path)
        st.caption(f"Source: `{base}`. Edit values and press the button to start a new conversation on the edited "
                   "copy. The agent code is unchanged; only the data differs.")
        edited = {}
        for name in EDITABLE:
            fname = TABLES[name][0]
            df = read_csv(base / fname)
            st.markdown(f"**{fname}**" + ("" if not df.empty else " (missing)"))
            if not df.empty:
                edited[fname] = st.data_editor(df, key=f"ed-{base}-{name}", num_rows="dynamic",
                                               hide_index=True, width="stretch")
        if st.button("Run with edited data", type="primary"):
            tmp = Path(tempfile.mkdtemp(prefix="scenario-edit-"))
            shutil.copytree(base, tmp, dirs_exist_ok=True)
            (tmp / "expected.json").unlink(missing_ok=True)  # known answers no longer apply
            for fname, df in edited.items():
                buf = io.StringIO()
                df.to_csv(buf, index=False, quoting=csv.QUOTE_MINIMAL)
                (tmp / fname).write_text(buf.getvalue(), encoding="utf-8")
            new_session(tmp, faults)
            st.session_state.custom = True
            st.rerun()
