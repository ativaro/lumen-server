//! The account lines a Dauerfreigabe may cover (decision of 09.12.2026): creating an account, locking it and a group the
//! approved line names itself. Unlocking stands only in the way back, which touches no account without a question
//! (`infrastructure_changes::execute`). Nothing else about accounts: never a password, a
//! second factor, a key, rights or deleting. A line that is not exactly one of these forms is judged by every account
//! word, as before (`infrastructure_standing::barred`).

use crate::infrastructure_guides as guides;
use serde_json::Value;

#[derive(Debug, PartialEq, Eq, Clone, Copy)]
pub(crate) enum Kind {
    Create,
    Lock,
    Unlock,
    Group,
}

#[derive(Debug, PartialEq, Eq)]
pub(crate) struct Account {
    pub kind: Kind,
    /// The account as the line names it, a word or `<placeholder>`; a new one over a web interface by its login name.
    pub name: String,
}

/// Groups that are as good as root on a common system.
const ROOTS: [&str; 13] = [
    "root", "wheel", "docker", "lxd", "incus", "libvirt", "disk", "shadow", "sys", "staff", "kmem",
    "adm", "microk8s",
];
/// The bodies that lock an account, and with the other value unlock it.
const FLAGS: [(&str, bool); 6] = [
    ("enabled", false),
    ("active", false),
    ("accountEnabled", false),
    ("disabled", true),
    ("locked", true),
    ("suspended", true),
];

/// The names under which the one field of a group's body says who joins (beside the login names).
const MEMBERS: [&str; 4] = ["user", "member", "memberid", "accountid"];
/// The body of a new account over a web interface holds its login name, its name and its mail address, as text, and
/// nothing else (keys compared without case, `_` and `-`). What else a body can say (rights, a second factor, keys,
/// groups) cannot be listed, so every other field waits for the person.
const LOGINS: [&str; 5] = ["username", "login", "loginname", "userid", "uid"];
const NAMES: [&str; 10] = [
    "name",
    "displayname",
    "fullname",
    "firstname",
    "givenname",
    "lastname",
    "surname",
    "familyname",
    "email",
    "mail",
];

/// A field name as the two lists compare it.
fn field(key: &str) -> String {
    key.to_ascii_lowercase().replace(['_', '-'], "")
}

/// One word of a line that can be an account: nothing a shell or a URL reads as more, or a placeholder.
fn name(token: &str) -> bool {
    let inner = token
        .strip_prefix('<')
        .and_then(|token| token.strip_suffix('>'))
        .unwrap_or(token);
    !inner.is_empty()
        && !inner.starts_with('-')
        && inner
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'.' | b'_' | b'-'))
}

/// A group written out by name in the line, none that gives root's rights. A number says nothing (27 is `sudo` on
/// Debian).
fn group(token: &str) -> bool {
    let lower = token.to_ascii_lowercase();
    name(token)
        && !token.starts_with('<')
        && !token.bytes().all(|b| b.is_ascii_digit())
        && !ROOTS.contains(&lower.as_str())
        && !lower.contains("admin")
        && !lower.contains("sudo")
}

fn groups(list: &str) -> bool {
    list.split(',').all(group)
}

fn shell(command: &str) -> Option<(Kind, &str)> {
    let tokens: Vec<&str> = command.split_whitespace().collect();
    let tokens = tokens.strip_prefix(&["sudo"]).unwrap_or(&tokens);
    let found = match tokens {
        ["usermod", "-L", who]
        | ["usermod", "-e", "1", who]
        | ["usermod", "-L", "-e", "1", who]
        | ["chage", "-E", "0", who] => (Kind::Lock, *who),
        ["usermod", "-U", who] | ["chage", "-E", "-1", who] => (Kind::Unlock, *who),
        ["usermod", "-aG", list, who] if groups(list) => (Kind::Group, *who),
        ["gpasswd", "-a" | "-d", who, into] | ["adduser", who, into]
            if !who.starts_with('-') && group(into) =>
        {
            (Kind::Group, *who)
        }
        ["useradd", options @ .., who] => {
            let mut rest = options;
            while !rest.is_empty() {
                rest = match rest {
                    ["-m", rest @ ..] => rest,
                    ["-c", text, rest @ ..] if name(text) => rest,
                    ["-G", list, rest @ ..] if groups(list) => rest,
                    _ => return None,
                };
            }
            (Kind::Create, *who)
        }
        ["adduser", options @ .., who] => {
            let mut rest = options;
            while !rest.is_empty() {
                rest = match rest {
                    ["--disabled-password", rest @ ..] => rest,
                    ["--gecos", "\"\"", rest @ ..] => rest,
                    _ => return None,
                };
            }
            (Kind::Create, *who)
        }
        _ => return None,
    };
    name(found.1).then_some(found)
}

/// Whether one of the words of a line ends as the words for a group or its members do or as a command that changes
/// groups does (`lgroupmod`, `groupadd`), or begins with one (`group-add`). A service called groupoffice, groupware or member-portal does not.
pub(crate) fn of_groups(text: &str) -> bool {
    const ENDS: [&str; 16] = [
        "group",
        "groups",
        "member",
        "members",
        "membership",
        "memberships",
        "gruppe",
        "gruppen",
        "mitglied",
        "mitglieder",
        "groupadd",
        "groupdel",
        "groupmod",
        "groupmems",
        "memberuid",
        "memberof",
    ];
    text.to_lowercase()
        .split(|c: char| !(c.is_alphanumeric() || c == '-' || c == '_'))
        .any(|word| {
            matches!(word.split(['-', '_']).next(), Some("group" | "groups"))
                || ENDS.iter().any(|end| word.ends_with(end))
        })
}

/// An account call over a web interface. In its path only the account itself is left open (who the person is, never
/// where), and only the form that puts it into a group speaks of groups or teams.
fn web(command: &str) -> Option<Account> {
    let account = form(command)?;
    let path = guides::call(command)?.path;
    let more = path.split('/').any(|part| {
        if account.kind != Kind::Create && part == account.name {
            return false;
        }
        let part = part.to_ascii_lowercase();
        part.contains('<')
            || account.kind != Kind::Group
                && (of_groups(&part) || part == "team" || part.ends_with("teams"))
    });
    (!more).then_some(account)
}

fn form(command: &str) -> Option<Account> {
    let call = guides::call(command)?;
    if call.path.contains('?') {
        return None;
    }
    let parts: Vec<&str> = call.path.trim_matches('/').split('/').collect();
    let lower: Vec<String> = parts.iter().map(|part| part.to_ascii_lowercase()).collect();
    let low: Vec<&str> = lower.iter().map(String::as_str).collect();
    let body = match &call.body {
        None => None,
        Some(Value::Object(body)) => Some(body),
        Some(_) => return None,
    };
    let empty = body.is_none_or(serde_json::Map::is_empty);
    // The one value a body names, for „this person into that group“.
    let only = body
        .filter(|body| body.len() == 1)
        .and_then(|body| body.iter().next());
    let account = |kind, who: &str| {
        name(who).then(|| Account {
            kind,
            name: who.to_owned(),
        })
    };
    let put = matches!(call.method, "POST" | "PUT");
    let n = parts.len();
    if low.contains(&"groups") {
        if !put {
            return None;
        }
        return match (low.as_slice(), parts.as_slice()) {
            ([.., "users" | "accounts", _, "groups", _], [.., who, _, into])
                if empty && group(into) =>
            {
                account(Kind::Group, who)
            }
            ([.., "groups", _, "members" | "users", _], [.., into, _, who])
                if empty && group(into) =>
            {
                account(Kind::Group, who)
            }
            ([.., "groups", _, "members" | "users"], [.., into, _]) if group(into) => {
                let (key, who) = only?;
                let key = field(key);
                let key = key.as_str();
                if !MEMBERS.contains(&key) && !LOGINS.contains(&key) && key != "id" {
                    return None;
                }
                account(Kind::Group, who.as_str()?)
            }
            _ => None,
        };
    }
    if n >= 3 && put && empty && matches!(low[n - 3], "users" | "accounts") {
        return match low[n - 1] {
            "disable" | "suspend" | "lock" | "deactivate" => account(Kind::Lock, parts[n - 2]),
            "enable" | "unsuspend" | "unlock" | "activate" => account(Kind::Unlock, parts[n - 2]),
            _ => None,
        };
    }
    if n >= 2
        && matches!(call.method, "PATCH" | "PUT")
        && matches!(low[n - 2], "users" | "accounts")
    {
        let (key, value) = only?;
        let locks = FLAGS.iter().find(|(flag, _)| flag == key)?.1;
        let kind = if value.as_bool()? == locks {
            Kind::Lock
        } else {
            Kind::Unlock
        };
        return account(kind, parts[n - 1]);
    }
    if call.method != "POST" || !matches!(low.last(), Some(&("users" | "accounts"))) {
        return None;
    }
    let mut login = None;
    for (key, value) in body? {
        let key = field(key);
        let value = value.as_str()?;
        if LOGINS.contains(&key.as_str()) {
            if login.replace(value).is_some() {
                return None;
            }
        } else if !NAMES.contains(&key.as_str()) {
            return None;
        }
    }
    account(Kind::Create, login?)
}

/// What an account line does, `None` for any other line.
pub(crate) fn line(command: &str) -> Option<Account> {
    match shell(command) {
        Some((kind, who)) => Some(Account {
            kind,
            name: who.to_owned(),
        }),
        None => web(command),
    }
}

/// Why the account lines of this plan, as they would be sent, may not run alone. `steps`: approved line, sent line,
/// whether it belongs to the way back.
pub(crate) fn plan(steps: &[(&str, &str, bool)]) -> Option<&'static str> {
    let mut seen = Vec::new();
    let mut one = None;
    for &(approved, sent, back) in steps {
        let Some(account) = line(sent) else {
            continue;
        };
        if seen.contains(&approved) {
            return Some("Jede Kontozeile läuft in einem Plan nur einmal.");
        }
        seen.push(approved);
        if account.kind == Kind::Unlock && !back {
            return Some("Entsperren geht nur als Rückweg.");
        }
        if account.name.eq_ignore_ascii_case("root") {
            return Some("Das Konto root wird nie ohne Erlaubnis geändert.");
        }
        if *one.get_or_insert_with(|| account.name.clone()) != account.name {
            return Some("Alle Kontozeilen eines Plans gelten demselben Konto.");
        }
    }
    None
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_create_lock_and_a_named_group_are_account_lines() {
        for (command, kind) in [
            ("useradd -m <name>", Kind::Create),
            ("sudo useradd -m -G vertrieb,lager <name>", Kind::Create),
            (
                "adduser --disabled-password --gecos \"\" <name>",
                Kind::Create,
            ),
            ("usermod -L <name>", Kind::Lock),
            ("chage -E 0 anna", Kind::Lock),
            ("usermod -U <name>", Kind::Unlock),
            ("usermod -aG vertrieb <name>", Kind::Group),
            ("gpasswd -d <name> vertrieb", Kind::Group),
            ("adduser <name> vertrieb", Kind::Group),
            ("POST /api/v1/users {\"username\":\"<name>\"}", Kind::Create),
            (
                "POST /api/v1/accounts {\"userId\":\"<name>\",\"display_name\":\"<full>\",\"firstName\":\"<first>\",\"last_name\":\"<last>\",\"email\":\"x@firma.example\"}",
                Kind::Create,
            ),
            ("PATCH /api/v1/users/<name> {\"enabled\":false}", Kind::Lock),
            (
                "PATCH /api/v1/users/<name> {\"enabled\":true}",
                Kind::Unlock,
            ),
            ("POST /api/v1/users/<name>/disable", Kind::Lock),
            ("PUT /api/v1/groups/vertrieb/members/<name>", Kind::Group),
            (
                "POST /api/v1/groups/vertrieb/members {\"user\":\"<name>\"}",
                Kind::Group,
            ),
        ] {
            assert_eq!(line(command).map(|a| a.kind), Some(kind), "{command}");
        }
        for command in [
            // Deleting, passwords, keys, rights, a group that is a placeholder or gives root's rights.
            "userdel <name>",
            "usermod -p x <name>",
            "useradd -p x <name>",
            "useradd -G <group> <name>",
            "useradd -G vertrieb,sudo <name>",
            "usermod -aG wheel <name>",
            "usermod -aG microk8s <name>",
            "gpasswd -a <name> microk8s",
            "usermod -aG 27 <name>",
            "usermod -aG <group> <name>",
            "gpasswd -a <name> domain-admins",
            "usermod -G vertrieb <name>",
            "usermod -aG vertrieb <name> ; id",
            "usermod -aG vertrieb $(id)",
            "DELETE /api/v1/users/<name>",
            "POST /api/v1/users {\"username\":\"<name>\",\"groups\":[\"x\"]}",
            "PATCH /api/v1/users/<name> {\"enabled\":false,\"password\":\"x\"}",
            "PUT /api/v1/groups/<group>/members/<name>",
            "PUT /api/v1/groups/admins/members/<name>",
            // In a group's body the one field names the member, nothing about what they may do there.
            "POST /api/v1/groups/vertrieb/members {\"owner\":\"<name>\"}",
            "POST /api/v1/groups/vertrieb/members {\"maintainer\":\"<name>\"}",
            "POST /api/v1/users/<name>/reset",
            // A new account's body holds its login name, its name and its mail address, nothing else.
            "POST /api/v1/users {\"username\":\"<name>\",\"type\":\"Administrator\"}",
            "POST /api/v1/users {\"username\":\"<name>\",\"twoFactorEnabled\":false}",
            "POST /api/v1/users {\"username\":\"<name>\",\"isadmin\":true}",
            "POST /api/v1/users {\"username\":\"<name>\",\"superadmin\":\"yes\"}",
            "POST /api/v1/users {\"username\":\"<name>\",\"owner\":\"<name>\"}",
            "POST /api/v1/users {\"username\":\"<name>\",\"is_staff\":true}",
            "POST /api/v1/users {\"username\":\"<name>\",\"sshkey\":\"abc\"}",
            "POST /api/v1/users {\"username\":\"<name>\",\"teams\":[\"a\"]}",
            "POST /api/v1/users {\"username\":\"<name>\",\"memberOf\":\"admins\"}",
            "POST /api/v1/users {\"username\":\"<name>\",\"displayName\":{\"admin\":true}}",
            "POST /api/v1/users {\"displayName\":\"<name>\"}",
            "POST /api/v1/users {\"username\":\"<name>\",\"login\":\"<other>\"}",
            // In the path only the account itself is left open, and only the group form speaks of groups or teams.
            "POST /api/v1/usergroups/<group>/users {\"username\":\"<name>\"}",
            "POST /api/v1/group/<group>/users {\"username\":\"<name>\"}",
            "POST /api/v1/gruppen/<gruppe>/users {\"username\":\"<name>\"}",
            "POST /api/v1/teams/admins/users {\"username\":\"<name>\"}",
            "POST /api/v1/orgs/<org>/users {\"username\":\"<name>\"}",
            "PATCH /api/v1/teams/vertrieb/users/<name> {\"enabled\":false}",
            "PATCH /api/v1/orgs/<org>/users/<name> {\"enabled\":false}",
        ] {
            assert_eq!(line(command), None, "{command}");
        }
        // A service of such a name is no group.
        assert!(line("POST /api/v1/member-portal/users/<name>/disable").is_some());
    }

    #[test]
    fn a_plan_touches_one_account_once_and_unlocks_only_to_take_back() {
        let lock = ("usermod -L <name>", "usermod -L anna", false);
        let back = ("usermod -U <name>", "usermod -U anna", true);
        assert_eq!(plan(&[lock, back]), None);
        assert!(plan(&[lock, lock]).is_some());
        assert!(plan(&[("usermod -U <name>", "usermod -U anna", false)]).is_some());
        assert!(plan(&[lock, ("usermod -U <name>", "usermod -U bert", true)]).is_some());
        assert!(plan(&[("usermod -L <name>", "usermod -L root", false)]).is_some());
        let made = (
            "POST /a/users {\"username\":\"<name>\"}",
            "POST /a/users {\"username\":\"anna\"}",
            false,
        );
        assert_eq!(
            plan(&[
                made,
                (
                    "PUT /a/groups/g/users/<name>",
                    "PUT /a/groups/g/users/anna",
                    false
                )
            ]),
            None
        );
        assert!(
            plan(&[
                made,
                (
                    "PUT /a/groups/g/users/<name>",
                    "PUT /a/groups/g/users/bert",
                    false
                )
            ])
            .is_some()
        );
        // The new account is the one of its login name, not of any other field.
        assert!(
            plan(&[
                (
                    "POST /a/users {\"username\":\"<name>\",\"displayName\":\"<full>\"}",
                    "POST /a/users {\"username\":\"eve\",\"displayName\":\"anna\"}",
                    false
                ),
                (
                    "PATCH /a/users/<name> {\"disabled\":true}",
                    "PATCH /a/users/anna {\"disabled\":true}",
                    true
                ),
            ])
            .is_some()
        );
    }
}
