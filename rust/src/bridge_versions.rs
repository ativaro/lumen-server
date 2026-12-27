//! Part of the signed release, shared by both update managers. A change to a
//! storage format needs a migration and a separate recovery plan.
use serde::{Deserialize, Serialize};

#[derive(Clone, Serialize, Deserialize, Debug, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct Component {
    pub version: String,
    pub storage: u32,
    pub protocol: u32,
}

#[derive(Clone, Serialize, Deserialize, Debug, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct Bridges {
    pub proton_mail: Component,
    pub proton_dav: Component,
}

impl Bridges {
    pub fn valid(&self) -> bool {
        [&self.proton_mail, &self.proton_dav].iter().all(|c| {
            c.protocol == 1
                && c.storage > 0
                && (1..=64).contains(&c.version.len())
                && c.version
                    .bytes()
                    .all(|v| v.is_ascii_alphanumeric() || b"._+-".contains(&v))
        })
    }

    pub fn permits(current: Option<&Self>, next: Option<&Self>) -> bool {
        match (current, next) {
            (None, None) => true,
            // The first version that names the services: nothing older to agree with.
            (None, Some(b)) => b.valid(),
            (Some(a), Some(b)) => {
                a.valid()
                    && b.valid()
                    && a.proton_mail.storage == b.proton_mail.storage
                    && a.proton_dav.storage == b.proton_dav.storage
            }
            _ => false,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn compatible_versions_keep_the_way_back() {
        let first = Component {
            version: "3.1".into(),
            storage: 1,
            protocol: 1,
        };
        let old = Bridges {
            proton_mail: first.clone(),
            proton_dav: first,
        };
        let mut new = old.clone();
        new.proton_mail.version = "4.0.0-rc1".into();
        assert!(Bridges::permits(None, None));
        assert!(Bridges::permits(Some(&old), Some(&new)));
        assert!(Bridges::permits(Some(&new), Some(&old)));
        assert!(!Bridges::permits(Some(&old), None));
        // A server that names none yet gets them with a version whose contract is whole.
        assert!(Bridges::permits(None, Some(&old)));
        let mut unknown = old.clone();
        unknown.proton_mail.protocol = 2;
        assert!(!Bridges::permits(None, Some(&unknown)));
        new.proton_dav.storage = 2;
        assert!(!Bridges::permits(Some(&old), Some(&new)));
        new.proton_dav.storage = 1;
        new.proton_mail.protocol = 2;
        assert!(!Bridges::permits(Some(&old), Some(&new)));
    }
}
