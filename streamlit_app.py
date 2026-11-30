"""Run with python -m streamlit run streamlit_app.py --server.address 127.0.0.1."""

import re
from html import escape

import streamlit as st

from core.research_chat import (
    ask_codex,
    codex_executable,
    list_daily_html,
    list_dates,
    list_sessions,
    load_materials,
    load_session,
    new_session,
    save_session,
    session_lock,
)


def show_references(references):
    for reference in references:
        st.text(f'[{reference["citation"]}] {reference["title"]}')
        if url := reference.get("url"):
            st.link_button("打开原文", url)


def show_daily_html(selected_days):
    archives = list_daily_html()
    with st.expander("日报 HTML 预览"):
        if not archives:
            st.caption("暂无归档的 HTML 日报。")
            return
        dates = sorted(archives, reverse=True)
        preferred = next((day for day in selected_days if day in archives), dates[0])
        day = st.selectbox("预览日期", dates, index=dates.index(preferred), key="daily-html-date")
        reports = archives[day]
        names = sorted(reports, key=lambda name: (name != "综合日报", name))
        report_type = st.selectbox("简报", names, key=f"daily-html-report-{day}")
        path = reports[report_type]
        try:
            document = path.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            st.warning("无法读取此 HTML 日报。")
            return
        document = re.sub(r"<head\b[^>]*>", r'\g<0><base target="_blank">', document,
                          count=1, flags=re.IGNORECASE)
        frame_document = escape(document).replace("\n", "&#10;").replace("\t", "&#9;")
        st.markdown(
            f'<iframe title="{escape(report_type)}" sandbox="allow-popups allow-popups-to-escape-sandbox" '
            f'style="width:100%;height:620px;border:0;background:white" '
            f'srcdoc="{frame_document}"></iframe>',
            unsafe_allow_html=True,
        )


st.set_page_config(page_title="iDeer 研究对话", page_icon="◈")
st.markdown("""
<style>
[data-testid="stSidebar"] {background-color: var(--secondary-background-color, #eef1f8);}
.stMainBlockContainer {max-width: 54rem; padding-top: 2.5rem;}
[data-testid="stChatMessage"] {border-radius: 1.25rem;}
[data-testid="stChatMessage"]:has([data-testid="stChatMessageAvatarUser"]) {
    padding: .8rem 1rem; border: 1px solid #8297c650;
}
[data-testid="stChatInput"] {border-radius: 1.4rem;}
.ideer-brand {color: var(--text-color, #5b68a5); opacity: .72; font-size: .9rem;
    font-weight: 650; letter-spacing: .08em;}
</style>
""", unsafe_allow_html=True)

days = list_dates()
sessions = list_sessions()
by_id = {session["id"]: session for session in sessions}

with st.sidebar:
    st.title("iDeer")
    if st.button("＋ 新对话", use_container_width=True):
        st.session_state.pop("active", None)
        st.session_state.pop("draft", None)
        st.rerun()
    if sessions:
        st.subheader("会话")
    for record in sessions:
        active = st.session_state.get("active") == record["id"]
        if st.button(record["title"], key=record["id"], use_container_width=True,
                     type="primary" if active else "tertiary", help=record["title"]):
            st.session_state.active = record["id"]
            st.rerun()

active = st.session_state.get("active")
if active in by_id:
    session = by_id[active]
else:
    if "draft" not in st.session_state:
        st.session_state.draft = new_session(days[:1])
    session = st.session_state.draft

uid = session["id"]
st.markdown('<p class="ideer-brand">iDeer / 研究对话</p>', unsafe_allow_html=True)
st.title(session["title"] if session["messages"] else "今天想研究什么？")

article_widget = f"{uid}-materials"
with st.expander("参考资料", expanded=not session["messages"]):
    selected_days = st.multiselect("日报日期", days,
                                   default=[day for day in session["dates"] if day in days],
                                   key=f"{uid}-dates",
                                   on_change=st.session_state.pop,
                                   args=(article_widget, None))
    catalog = load_materials(selected_days)
    # Remember selections outside the current date filter so users can return to them.
    selection_key = f"{uid}-selection"
    if selection_key not in st.session_state:
        st.session_state[selection_key] = session["materials"]
    previous = st.session_state[selection_key]
    selected = st.multiselect("文章与 Ideas", list(catalog),
                              default=[key for key in previous if key in catalog],
                              format_func=lambda key: catalog[key].label,
                              key=article_widget)
    selection = [key for key in previous if key not in catalog] + selected
    st.session_state[selection_key] = selection
    materials = [catalog[key] for key in selected]
    references = [item.reference() for item in materials]
    if materials:
        st.caption(f"本轮引用 {len(materials)} 项资料")
        show_references(references)
    elif not catalog:
        st.caption("所选日期暂无可用资料。")

show_daily_html(selected_days)

if (selected_days != session["dates"] or selection != session["materials"]) and uid in by_id:
    try:
        with session_lock(uid):
            latest = load_session(uid)
            latest.update(dates=selected_days, materials=selection)
            save_session(latest)
    except (RuntimeError, OSError) as error:
        st.warning(str(error))
elif uid not in by_id:
    session.update(dates=selected_days, materials=selection)

for message in session["messages"]:
    with st.chat_message(message["role"]):
        st.markdown(message["content"])
        if message.get("references"):
            with st.expander("本轮资料"):
                show_references(message["references"])

if not session["messages"]:
    st.caption("选几篇文章比较方法与证据，或选一个 Idea 讨论假设和验证方案。")

available = bool(codex_executable())
if not available:
    st.info("请安装并登录 Codex CLI，或设置 IDEER_CODEX_BIN 指向已安装的可执行文件。")

question = st.chat_input("输入你的研究问题", disabled=not available)
retry_key = f"{uid}-retry"
if question and question.strip():
    st.session_state[retry_key] = question.strip()
elif st.session_state.get(retry_key):
    st.caption(f"待发送问题：{st.session_state[retry_key]}")
    if st.button("重试", disabled=not available):
        question = st.session_state[retry_key]
    if st.button("清除待发送问题"):
        st.session_state.pop(retry_key, None)
        st.rerun()

if question and question.strip():
    question = question.strip()
    try:
        with session_lock(uid):
            latest = load_session(uid) if uid in by_id else session
            record = dict(latest, dates=selected_days, materials=selection)
            with st.chat_message("user"):
                st.markdown(question)
            with st.spinner("Codex 正在阅读资料并组织回答…"):
                try:
                    answer, thread = ask_codex(question, record, materials)
                except RuntimeError:
                    # A partial turn may already be in the native thread. Rebuild from saved turns.
                    record["thread_id"] = None
                    if uid in by_id:
                        save_session(record)
                    raise
            record["messages"] = record["messages"] + [
                {"role": "user", "content": question, "references": references},
                {"role": "assistant", "content": answer},
            ]
            record["thread_id"] = thread
            if not latest["messages"]:
                record["title"] = " ".join(question.split())[:42]
            save_session(record)
    except (RuntimeError, OSError) as error:
        st.error(str(error))
    else:
        st.session_state.active = uid
        st.session_state.pop("draft", None)
        st.session_state.pop(retry_key, None)
        st.rerun()
