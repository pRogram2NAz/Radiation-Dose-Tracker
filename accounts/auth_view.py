"""Sign-in, first-run setup, forced password change, account page and user admin."""
import datetime as dt
import streamlit as st
import dose_core as dc
import auth

CSS = """<style>
.login-box { max-width: 26rem; margin: 3rem auto 0 auto; }
.login-title { font-size: 1.7rem; font-weight: 700; margin-bottom: .2rem; }
.login-sub { opacity: .65; margin-bottom: 1.2rem; }
</style>"""


def _header(sub):
    st.markdown(CSS + f'<div class="login-box"><div class="login-title">☢️ Dose Tracker</div>'
                      f'<div class="login-sub">{sub}</div></div>', unsafe_allow_html=True)


def _centered():
    return st.columns([1, 1.2, 1])[1]


def _setup(conn):
    _header("First-time setup: create the administrator account")
    with _centered():
        with st.form("setup"):
            full = st.text_input("Full name")
            user = st.text_input("Username")
            pw = st.text_input("Password", type="password")
            pw2 = st.text_input("Repeat password", type="password")
            st.caption(f"At least {auth.MIN_PASSWORD} characters with a letter and a digit.")
            ok = st.form_submit_button("Create administrator", type="primary")
        if ok:
            try:
                if pw != pw2:
                    raise ValueError("Passwords do not match")
                auth.create_user(conn, "setup", user, full, "Administrator", pw, must_change=False)
                st.success("Administrator created. You can sign in now.")
                st.rerun()
            except (ValueError, PermissionError) as e:
                st.error(str(e))


def _login(conn, notice=None):
    _header("Sign in to continue")
    with _centered():
        if notice:
            st.warning(notice)
        with st.form("login"):
            u = st.text_input("Username")
            pw = st.text_input("Password", type="password")
            ok = st.form_submit_button("Sign in", type="primary")
        if ok:
            row, err = auth.authenticate(conn, u, pw)
            if err:
                st.error(err)
            else:
                st.session_state["auth"] = {"username": row["username"], "salt": row["salt"],
                                            "last_seen": dt.datetime.now()}
                st.rerun()
        st.caption("Forgot your password? Ask a department administrator to reset it.")


def _force_change(conn, u):
    _header("Set a new password before continuing")
    with _centered():
        with st.form("force"):
            old = st.text_input("Temporary password", type="password")
            new = st.text_input("New password", type="password")
            new2 = st.text_input("Repeat new password", type="password")
            ok = st.form_submit_button("Change password", type="primary")
        if ok:
            try:
                if new != new2:
                    raise ValueError("Passwords do not match")
                auth.change_password(conn, u["username"], old, new)
                _keep_signed_in(conn, u["username"])
                st.rerun()
            except (ValueError, PermissionError) as e:
                st.error(str(e))
        if st.button("Sign out", key="force_out"):
            logout(conn, u["username"])


def _keep_signed_in(conn, username):
    """After changing your own password this session stays; all other sessions end."""
    if "auth" in st.session_state:
        st.session_state["auth"]["salt"] = auth.get_user(conn, username)["salt"]


def logout(conn, username):
    dc.audit(conn, username, "logout", "")
    st.session_state.clear()
    st.rerun()


def gate(conn):
    """Returns the signed-in user row, or draws a sign-in screen and stops the script."""
    auth.init(conn)
    if auth.count_users(conn) == 0:
        _setup(conn)
        st.stop()
    state = st.session_state.get("auth")
    u, reason = auth.session_valid(conn, state)
    if u is None:
        if state:
            st.session_state.clear()
        _login(conn, reason)
        st.stop()
    if u["must_change"]:
        _force_change(conn, u)
        st.stop()
    return u


def account_page(conn, u):
    """One page for everyone: own account and password; administrators also manage users."""
    st.header("Account")
    if auth.can(u["role"], "manage_users"):
        t_me, t_users = st.tabs(["My account", "Manage users"])
        with t_me:
            _my_account(conn, u)
        with t_users:
            users_page(conn, u)
    else:
        _my_account(conn, u)


def _my_account(conn, u):
    st.write(f"**{u['full_name']}**  ·  username `{u['username']}`  ·  role **{u['role']}**")
    st.caption(f"Last sign-in: {u['last_login'] or '-'}. You are signed out after "
               f"{auth.IDLE_MINUTES} minutes without activity.")
    st.info("You can see your own radiation dose and this account page."
            if u["role"] == "Patient" else
            "Staff access: all pages. Changing limits, rules and user accounts depends on your role.")
    st.subheader("Change password")
    with st.form("chg"):
        old = st.text_input("Current password", type="password")
        new = st.text_input("New password", type="password")
        new2 = st.text_input("Repeat new password", type="password")
        ok = st.form_submit_button("Change password", type="primary")
    if ok:
        try:
            if new != new2:
                raise ValueError("Passwords do not match")
            auth.change_password(conn, u["username"], old, new)
            _keep_signed_in(conn, u["username"])
            st.success("Password changed.")
        except ValueError as e:
            st.error(str(e))


def users_page(conn, u):
    if not auth.can(u["role"], "manage_users"):
        st.error("Not allowed.")
        return
    st.caption("Accounts are created by an administrator. Roles decide what each person can do.")
    rows = auth.list_users(conn)
    st.dataframe([{"Username": r["username"], "Name": r["full_name"], "Role": r["role"],
                   "Patient ID": r["patient_id"] or "",
                   "Active": bool(r["active"]), "Must change password": bool(r["must_change"]),
                   "Locked until": r["locked_until"] or "", "Last sign-in": r["last_login"] or ""}
                  for r in rows], width="stretch", hide_index=True)
    t1, t2, t3 = st.tabs(["Add user", "Change role or deactivate", "Reset password"])
    with t1:
        with st.form("adduser", clear_on_submit=True):
            c1, c2 = st.columns(2)
            full = c1.text_input("Full name")
            name = c2.text_input("Username")
            role = c1.selectbox("Role", auth.ROLES)
            pw = c2.text_input("Temporary password", type="password",
                               help="The user must change it at first sign-in.")
            link = st.text_input("Patient ID (patient accounts only)")
            ok = st.form_submit_button("Create user", type="primary")
        if ok:
            try:
                auth.create_user(conn, u["username"], name, full, role, pw, must_change=True, patient_id=link)
                st.success(f"User {name} created. Give them the temporary password in person.")
                st.rerun()
            except (ValueError, PermissionError) as e:
                st.error(str(e))
    with t2:
        names = [r["username"] for r in rows]
        sel = st.selectbox("User", names, key="ur_sel")
        cur = auth.get_user(conn, sel)
        role = st.selectbox("Role", auth.ROLES, index=auth.ROLES.index(cur["role"]), key=f"ur_role_{sel}")
        act = st.checkbox("Account active", bool(cur["active"]), key=f"ur_act_{sel}")
        if cur["locked_until"] and st.button("Unlock account", key="ur_unlock"):
            auth.unlock(conn, u["username"], sel)
            st.rerun()
        if st.button("Save", key="ur_save"):
            try:
                auth.update_user(conn, u["username"], sel, role=role, active=act)
                st.success("Saved.")
                st.rerun()
            except (ValueError, PermissionError) as e:
                st.error(str(e))
    with t3:
        sel = st.selectbox("User", [r["username"] for r in rows], key="rp_sel")
        pw = st.text_input("New temporary password", type="password", key="rp_pw")
        if st.button("Reset password", key="rp_go"):
            try:
                auth.reset_password(conn, u["username"], sel, pw)
                st.success(f"Password reset for {sel}. They must change it at next sign-in.")
            except (ValueError, PermissionError) as e:
                st.error(str(e))
