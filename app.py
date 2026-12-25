"""实训室设备借用与归还助手：本地可操作界面。"""
from datetime import date

import streamlit as st

import ai
import store

st.set_page_config(page_title="实训室设备借用与归还助手", layout="wide")

st.markdown(
    """
    <style>
    .block-container {padding-top: 2.4rem; padding-bottom: 3rem; max-width: 1180px;}
    h1 {font-weight: 600; letter-spacing: .4px; color: #3a4560; margin-bottom: .3rem;}
    h2, h3 {font-weight: 560; color: #44506b;}
    [data-testid="stSidebar"] {background: #f2f4fa;}
    [data-testid="stMetric"] {
        background: #ffffff; border: 1px solid #e9edf6; border-radius: 14px;
        padding: 14px 18px; box-shadow: 0 2px 12px rgba(92, 108, 148, .06);
    }
    [data-testid="stMetricLabel"] p {color: #7c86a2; font-size: .85rem;}
    [data-testid="stMetricValue"] {color: #3f4d6e;}
    [data-testid="stForm"] {
        background: #ffffff; border: 1px solid #e9edf6; border-radius: 14px;
        padding: 1rem 1.1rem;
    }
    [data-testid="stExpander"] details {
        background: #ffffff; border: 1px solid #e9edf6; border-radius: 14px;
    }
    div[data-testid="stDataFrame"] {
        border: 1px solid #e9edf6; border-radius: 12px; overflow: hidden;
    }
    .stTabs [data-baseweb="tab-list"] {gap: .35rem; border-bottom: 1px solid #e9edf6;}
    .stTabs [data-baseweb="tab"] {
        border-radius: 10px 10px 0 0; padding: .5rem 1.1rem; color: #7c86a2;
    }
    .stTabs [aria-selected="true"] {background: #eef1fa; color: #3f4d6e;}
    .stButton > button, .stFormSubmitButton > button {
        border-radius: 10px; border: 1px solid #dfe5f1; background: #ffffff; color: #3f4d6e;
    }
    .stButton > button:hover, .stFormSubmitButton > button:hover {
        border-color: #b9c6e6; background: #f6f8fd; color: #3f4d6e;
    }
    [data-testid="stCaptionContainer"] p {color: #8b93a7;}
    </style>
    """,
    unsafe_allow_html=True,
)


@st.cache_resource
def database():
    conn = store.connect()
    if conn.execute("SELECT COUNT(*) FROM devices").fetchone()[0] == 0:
        store.rebuild_from_csv(conn)
    return conn


conn = database()


def state_text(row, today):
    return "逾期未还" if row["due_date"] and row["due_date"] < today else "在外"


def out_rows(rows, today):
    return [{
        "资产编号": r["asset_no"],
        "设备": f"{r['name']}（{r['model']}）",
        "借用人": r["borrower"],
        "用途": r["purpose"] or "",
        "借出签认": r["loan_at"],
        "经手老师": r["loan_teacher"],
        "约定归还日": r["due_date"] or "未约定",
        "状态": state_text(r, today),
    } for r in rows]


with st.sidebar:
    st.caption(f"数据文件：{store.DEFAULT_DB}")
    st.caption("试用时把 BORROW_DB 指向副本，练习记录就不会混进交付数据。")

st.title("实训室设备借用与归还助手")
st.caption("按登记簿记账：只有老师实际交付、实际点收，才算借出和归还。")

tab_overview, tab_lend, tab_receive, tab_history, tab_credit = st.tabs(
    ["交接概览", "借出", "归还", "设备历史", "信誉分"])

today = date.today().isoformat()

with tab_overview:
    out = store.out_list(conn)
    overdue = store.overdue_list(conn, today)
    column1, column2, column3 = st.columns(3)
    column1.metric("设备总数", len(store.all_devices(conn)))
    column2.metric("仍在外面", len(out))
    column3.metric("逾期未还", len(overdue))
    if out:
        st.dataframe(out_rows(out, today), hide_index=True)
    else:
        st.info("当前没有在外的设备。")
    st.caption("约定归还日到了、或同学说已经还了，都不自动结清，以点收为准。")

with tab_lend:
    st.text_area("把老师或同学的话粘进来", key="raw_text", height=90)
    if st.button("整理成借用信息", type="primary"):
        try:
            st.session_state["candidate"] = ai.extract(st.session_state.get("raw_text", ""))
            st.session_state.pop("extract_error", None)
        except ai.ExtractionError as exc:
            st.session_state.pop("candidate", None)
            st.session_state["extract_error"] = str(exc)

    if st.session_state.get("extract_error"):
        st.error(st.session_state["extract_error"])

    candidate = st.session_state.get("candidate") or {}
    if candidate:
        st.success("已整理出候选字段，请逐项核对后再确认借出。")
        if candidate.get("evidence"):
            st.caption("原文依据：" + candidate["evidence"])
        if not candidate.get("asset_no"):
            st.warning("原文没能确定资产编号，请按实物贴纸手工选择。")

    devices = [d["asset_no"] for d in store.all_devices(conn)]
    guess = candidate.get("asset_no")
    if guess and guess not in devices:
        st.warning(f"候选编号“{guess}”不在设备台账里，请重新核对。")
    index = devices.index(guess) if guess in devices else 0

    with st.form("lend_form"):
        st.markdown("**确认后借出**")
        asset = st.selectbox("资产编号（按实物贴纸核对）", devices, index=index)
        borrower = st.text_input("借用人", value=candidate.get("borrower") or "")
        purpose = st.text_input("用途", value=candidate.get("purpose") or "")
        due = st.text_input("约定归还日 YYYY-MM-DD（留空表示没有约定）",
                            value=candidate.get("due_date") or "")
        teacher = st.text_input("经手老师（签认）")
        submitted = st.form_submit_button("确认借出")

    if submitted:
        try:
            store.lend(conn, asset, borrower, teacher, purpose, due)
        except store.BusinessError as exc:
            st.error(str(exc))
        else:
            st.session_state.pop("candidate", None)
            st.success(f"{asset} 已借出给 {borrower}。")
            st.rerun()

with tab_receive:
    out = store.out_list(conn)
    if not out:
        st.info("当前没有在外的设备，没有可点收的记录。")
    else:
        options = {f"{r['asset_no']}｜{r['borrower']}｜借出于 {r['loan_at']}": r["asset_no"]
                   for r in out}
        with st.form("receive_form"):
            pick = st.selectbox("选择要点收的设备（按实物编号核对）", list(options))
            teacher = st.text_input("点收老师（签认）")
            submitted = st.form_submit_button("确认点收")
        if submitted:
            try:
                store.receive(conn, options[pick], teacher)
            except store.BusinessError as exc:
                st.error(str(exc))
            else:
                st.success(f"{options[pick]} 已点收收回。")
                st.rerun()
    st.caption("同一台设备只有点收后才能再次借出。")

    with st.expander("登记异常（损坏 / 丢失）"):
        st.caption("异常只追加事件，不改动历史借还记录；会影响借用人信誉分。")
        with st.form("incident_form"):
            asset_i = st.selectbox("资产编号", [d["asset_no"] for d in store.all_devices(conn)])
            kind_i = st.selectbox("类型", ["损坏", "丢失"])
            who_i = st.text_input("借用人")
            note_i = st.text_input("说明（可选）")
            teacher_i = st.text_input("经手老师（签认）", key="incident_teacher")
            ok_i = st.form_submit_button("登记异常")
        if ok_i:
            try:
                store.report_incident(conn, asset_i, who_i, kind_i, teacher_i, note_i)
            except store.BusinessError as exc:
                st.error(str(exc))
            else:
                st.success(f"已登记 {asset_i} {kind_i}。")
                st.rerun()

with tab_history:
    assets = [d["asset_no"] for d in store.all_devices(conn)]
    asset = st.selectbox("按设备查历史", assets, key="history_asset")
    st.write(f"**{asset}** 当前状态：{store.device_state(conn, asset)}")
    history = store.device_history(conn, asset)
    if history:
        st.dataframe([{
            "页码行号": r["page_row"] or "本机登记",
            "借用人": r["borrower"],
            "用途": r["purpose"] or "",
            "借出签认": r["loan_at"],
            "经手老师": r["loan_teacher"],
            "约定归还日": r["due_date"] or "未约定",
            "点收签认": r["return_at"] or "未点收",
            "点收老师": r["return_teacher"] or "",
        } for r in history], hide_index=True)
    else:
        st.caption("这台设备目前没有借用记录。")

with tab_credit:
    st.caption(f"满分 {store.SCORE_BASE}：逾期 −{store.OVERDUE_PENALTY}/笔，损坏 −{store.DAMAGE_PENALTY}，"
               f"丢失 −{store.LOSS_PENALTY}，连续 {store.BONUS_EVERY} 笔按时点收 +{store.BONUS_STEP}，"
               f"低于 {store.MIN_SCORE} 分不再借出。")
    credits = store.all_credits(conn, today)
    if credits:
        st.dataframe([{
            "借用人": c["borrower"],
            "信誉分": c["score"],
            "逾期": c["overdue"],
            "损坏": c["damaged"],
            "丢失": c["lost"],
            "连续按时": c["streak"],
            "手动调整": c["manual"],
            "是否可借": "可借" if not c["blocked"] else "暂不借出",
        } for c in sorted(credits, key=lambda c: (c["score"], c["borrower"]))],
            hide_index=True)
    else:
        st.caption("还没有借用人记录。")
    st.caption("逾期口径：约定归还日已过仍未点收，或点收时间晚于约定归还日；"
               "已报丢失的设备不再按逾期重复扣分。分数实时推算，不改写历史记录。")

    with st.form("adjust_form"):
        st.markdown("**手动加减分**（需写明理由，留时间与经手人）")
        who_adj = st.selectbox("借用人", [c["borrower"] for c in credits] or ["（暂无记录）"],
                               key="adj_borrower")
        delta = st.number_input("调整分值（正数加分、负数扣分）", min_value=-50, max_value=50,
                                value=5, step=5, key="adj_delta")
        reason = st.text_input("理由", key="adj_reason")
        teacher_adj = st.text_input("经手老师（签认）", key="adj_teacher")
        ok_adj = st.form_submit_button("确认调整")
    if ok_adj:
        try:
            store.adjust_credit(conn, who_adj, int(delta), reason, teacher_adj)
        except store.BusinessError as exc:
            st.error(str(exc))
        else:
            st.success(f"已为 {who_adj} 登记 {int(delta):+d} 分。")
            st.rerun()
