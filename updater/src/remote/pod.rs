//! The peer shares its network only with the loopback relay. The updater's
//! ReadWriteOnce volume stays on the same node, mounted only at two subpaths.
use super::*;

impl Peer<'_> {
    async fn pod(&self, suffix: &str) -> Result<Option<Value>> {
        let pod = format!("pod/{}{suffix}", self.network()?);
        let text = self
            .runtime
            .kubectl("get", &[&pod, "--ignore-not-found", "-o", "json"])
            .await?;
        if text.trim().is_empty() {
            return Ok(None);
        }
        let found: Value = serde_json::from_str(&text)?;
        let labels = &found["metadata"]["labels"];
        ensure!(
            labels["li.lumen.remote"] == self.provider.id
                && labels["app.kubernetes.io/instance"]
                    == self.runtime.cluster.as_ref().unwrap().name,
            "Adresse geändert."
        );
        Ok(Some(found))
    }

    async fn remove_pod(&self, suffix: &str) -> Result<()> {
        if self.pod(suffix).await?.is_some() {
            let name = format!("pod/{}{suffix}", self.network()?);
            self.runtime
                .kubectl("delete", &[&name, "--ignore-not-found", "--wait=true"])
                .await?;
        }
        Ok(())
    }

    pub(super) async fn pod_stop(&self) -> Result<()> {
        self.remove_pod("").await?;
        self.remove_pod("-pull").await
    }

    async fn create_pod(&self, pod: &Value) -> Result<()> {
        let created = self
            .runtime
            .kube("create", &["-f", "-"], Some(pod.to_string().as_bytes()))
            .await?;
        ensure!(created.status.success(), "Anbieter ist nicht bereit.");
        Ok(())
    }

    /// What a pod was asked to run. Kept beside the spec, where a cluster may rewrite the images.
    fn images(&self, peer: &str) -> Result<String> {
        let own = &self.runtime.itself.as_ref().context("Dienst fehlt.")?.image;
        Ok(format!("{peer} {own}"))
    }

    /// Ended for good (evicted, node shut down) or made for other images than asked for.
    fn stale(&self, pod: &Value, peer: &str) -> Result<bool> {
        Ok(matches!(
            pod["status"]["phase"].as_str(),
            Some("Failed" | "Succeeded")
        ) || pod["metadata"]["annotations"]["li.lumen.images"] != self.images(peer)?)
    }

    /// Fetch the replacement on the same node without mounting either
    /// identity or starting a second client. Keep the current pod on failure.
    pub(super) async fn preload(&self) -> Result<()> {
        let name = format!("{}-pull", self.network()?);
        let mut probe = self.manifest("", self.provider.image)?;
        probe["metadata"]["name"] = json!(name);
        let spec = &mut probe["spec"];
        let security = spec["containers"][0]["securityContext"].clone();
        spec["volumes"] = json!([]);
        spec["restartPolicy"] = json!("Never");
        spec["containers"] = json!([{"name":"peer","image":self.provider.image,
            "imagePullPolicy":"IfNotPresent","securityContext":security,
            "command":[self.provider.cli[0],"version"]}]);
        self.remove_pod("-pull").await?;
        self.create_pod(&probe).await?;
        let result = self.runtime.loaded(&format!("pod/{name}"), "peer").await;
        self.remove_pod("-pull").await?;
        result
    }

    fn manifest(&self, web: &str, peer: &str) -> Result<Value> {
        let c = self.runtime.cluster.as_ref().unwrap();
        let image = &self.runtime.itself.as_ref().context("Dienst fehlt.")?.image;
        let p = self.provider;
        let path = format!("updater/remote/{}", p.id);
        let security = json!({"allowPrivilegeEscalation":false, "capabilities":{"drop":["ALL"]}});
        let env = std::iter::once("HOME=/var/lib/peer")
            .chain(p.env.iter().copied())
            .filter_map(|v| v.split_once('='))
            .map(|(k, v)| json!({"name":k,"value":v}))
            .collect::<Vec<_>>();
        Ok(json!({
            "apiVersion":"v1","kind":"Pod",
            "metadata":{"name":self.network()?,"labels":{
                "li.lumen.remote":p.id,"app.kubernetes.io/instance":c.name
            },"annotations":{"li.lumen.images":self.images(peer)?}},
            "spec":{
                "automountServiceAccountToken":false,"enableServiceLinks":false,
                "nodeName":c.node,"imagePullSecrets":c.pull_secrets,
                "securityContext":{"runAsNonRoot":true,"runAsUser":10001,"runAsGroup":10001,
                    "seccompProfile":{"type":"RuntimeDefault"}},
                "volumes":[{"name":"state","persistentVolumeClaim":{"claimName":format!("{}-updater",c.name)}},
                           {"name":"tmp","emptyDir":{}}],
                "containers":[
                    {"name":"peer","image":peer,"imagePullPolicy":"IfNotPresent",
                     "securityContext":security,"command":[p.daemon[0]],"args":&p.daemon[1..],"env":env,
                     "volumeMounts":[
                        {"name":"state","mountPath":"/var/lib/peer","subPath":format!("{path}/identity")},
                        {"name":"state","mountPath":"/enroll","subPath":format!("{path}/enroll"),"readOnly":true},
                        {"name":"tmp","mountPath":"/tmp"}
                     ]},
                    {"name":"relay","image":image,"imagePullPolicy":"IfNotPresent",
                     "securityContext":security,"args":["forward-web","pass",web,"-","8443"]}
                ]
            }
        }))
    }

    pub(super) async fn pod_connect(&self, s: &State, enrolling: bool) -> Result<String> {
        let mut origin = self.origin()?;
        ensure!(!self.needs_domain(), "Adresse fehlt.");
        let through_ingress = self.provider.publish.is_empty();
        let web = if through_ingress {
            format!(
                "{}:{}",
                origin.domain().context("Adresse fehlt.")?,
                origin.port_or_known_default().context("Port fehlt.")?
            )
        } else {
            format!("{}-web:80", self.runtime.cluster.as_ref().unwrap().name)
        };
        let pod = self.manifest(&web, &s.digest)?;
        let old = self.pod("").await?;
        let usable = match &old {
            Some(running) => !enrolling && !self.stale(running, &s.digest)?,
            None => false,
        };
        if !usable {
            // At the click the image comes first: the sign-in has a deadline and its key counts
            // once. A pod lost later does not wait for the registry, its node may have the image.
            if s.state == "starting" {
                self.preload().await?;
            }
            if old.is_some() {
                self.remove_pod("").await?;
            }
            self.create_pod(&pod).await?;
        }
        let name = self.authenticate(s, enrolling).await?;
        if through_ingress {
            origin
                .set_port(Some(8443))
                .map_err(|_| anyhow::anyhow!("Port fehlt."))?;
            Ok(origin.origin().ascii_serialization())
        } else {
            Ok(format!("https://{name}"))
        }
    }

    pub(super) async fn pod_healthy(&self, s: &State, address: &str) -> Result<()> {
        match self.pod("").await? {
            Some(pod) if !self.stale(&pod, &s.digest)? => {
                let name = self.name().await?;
                ensure!(
                    self.provider.publish.is_empty() || address == format!("https://{name}"),
                    "Name geändert."
                );
            }
            _ => ensure!(self.connect(s, false).await? == address, "Name geändert."),
        }
        Ok(())
    }
}
