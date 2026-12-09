"""Exercise real Helm rendering; no cluster, application data or credentials needed."""
import copy
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
CHART = ROOT / 'lumen-server'
HELM = os.environ.get('LUMEN_HELM_BIN', 'helm')
VALUES = yaml.safe_load((ROOT / 'tests/values.yaml').read_text())


def render(values, name='lumen-test'):
    with tempfile.NamedTemporaryFile(mode='w', suffix='.json') as file:
        json.dump(values, file)
        file.flush()
        return subprocess.run([HELM, 'template', name, str(CHART), '-f', file.name],
                              capture_output=True, text=True, timeout=30)


class ChartTests(unittest.TestCase):
    def test_install_notes_use_the_configured_local_port(self):
        # `helm template` omits NOTES.txt and `helm install --dry-run` wants a cluster (the caller's
        # kubeconfig), so a copy of the chart renders the notes into one template.
        with tempfile.TemporaryDirectory() as folder:
            chart = Path(shutil.copytree(CHART, Path(folder) / CHART.name))
            (chart / 'templates/notes.yaml').write_text(
                'notes: {{ include (print $.Template.BasePath "/NOTES.txt") . | quote }}\n')
            for origin, expected in [('http://localhost:18081', '18081:80'),
                                     ('http://localhost', '80:80')]:
                result = subprocess.run([HELM, 'template', 'lumen-test', str(chart),
                                         '--show-only', 'templates/notes.yaml',
                                         '--set-string', 'server.origin='+origin],
                                        capture_output=True, text=True, timeout=30)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn('port-forward service/lumen-test-web '+expected, result.stdout)

    def test_external_dockerfiles_have_no_internal_registry_base(self):
        for name in ('Dockerfile', 'Dockerfile.web', 'Dockerfile.code-runtime', 'rest-server/Dockerfile'):
            text = (ROOT.parent / name).read_text()
            bases = re.findall(r'^FROM\s+(?:--platform=\S+\s+)?(\S+)', text, re.MULTILINE)
            self.assertTrue(bases, name)
            self.assertFalse(any(base.startswith('git.example.com/') for base in bases), name)

    def test_registry_example_pins_every_own_image(self):
        result = render(yaml.safe_load((ROOT / 'examples/values-registry.yaml').read_text()))
        self.assertEqual(result.returncode, 0, result.stderr)
        images = set(re.findall(r'^\s+image: "([^"]+)"', result.stdout, re.MULTILINE))
        own = [image for image in images if not image.startswith('postgres:')]
        self.assertEqual(len(own), 4)
        for image in own:
            self.assertRegex(image, r'^git\.example\.com/lumen/[a-z-]+@sha256:[a-f0-9]{64}$')

    def documents(self, values=None):
        result = render(values or VALUES)
        self.assertEqual(result.returncode, 0, result.stderr)
        return [d for d in yaml.safe_load_all(result.stdout) if d]

    def test_missing_image_and_origin_fail_before_installation(self):
        for section, name in [('images', 'api'), ('images', 'web'), ('images', 'code'),
                              ('server', 'origin')]:
            with self.subTest(section=section, name=name):
                values = copy.deepcopy(VALUES)
                values[section][name] = ''
                result = render(values)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(name, result.stderr)

    def test_defaults_need_no_values_file_and_keep_tokens_out_of_runtime_containers(self):
        first, second = render({}), render({})
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(first.stdout, second.stdout)
        docs = list(filter(None, yaml.safe_load_all(first.stdout)))
        app = next(d for d in docs if d['kind'] == 'StatefulSet'
                   and d['metadata']['name'].endswith('-app'))
        pod = app['spec']['template']['spec']
        self.assertFalse(pod['automountServiceAccountToken'])
        self.assertFalse(any(d['kind'] in ('Secret', 'ClusterRole', 'ClusterRoleBinding')
                             for d in docs))
        self.assertFalse(any(d['kind'] == 'Ingress' for d in docs))
        token_volume = next(v['name'] for v in pod['volumes'] if 'projected' in v)
        self.assertTrue(any(m['name'] == token_volume
                            for m in pod['initContainers'][0]['volumeMounts']))
        self.assertFalse(any(m['name'] == token_volume for c in pod['containers']
                             for m in c['volumeMounts']))
        for c in pod['containers'][:2]:
            env = {e['name']: e for e in c['env']}
            self.assertEqual(env['LUMEN_ORIGIN']['value'], 'http://localhost:18080')
            self.assertEqual(env['LUMEN_COOKIE_SECURE']['value'], 'false')
            self.assertEqual(env['LUMEN_SECRET_KEY']['valueFrom']['secretKeyRef']['name'],
                             'lumen-test-secret')
            self.assertNotIn('optional', env['LUMEN_SECRET_KEY']['valueFrom']['secretKeyRef'])
        role = next(d for d in docs if d['kind'] == 'Role')
        self.assertEqual(role['rules'], [
            {'apiGroups': [''], 'resources': ['secrets'], 'resourceNames': ['lumen-test-secret'],
             'verbs': ['get']},
            {'apiGroups': [''], 'resources': ['secrets'], 'verbs': ['create']},
        ])

    def test_cookie_security_follows_origin_and_can_be_overridden(self):
        for override, expected in [(None, 'true'), (False, 'false')]:
            values = copy.deepcopy(VALUES)
            values['server']['cookieSecure'] = override
            app = next(d for d in self.documents(values) if d['kind'] == 'StatefulSet'
                       and d['metadata']['name'].endswith('-app'))
            env = {e['name']: e for e in app['spec']['template']['spec']['containers'][0]['env']}
            self.assertEqual(env['LUMEN_COOKIE_SECURE']['value'], expected)

    def test_the_worker_works_on_three_runs_at_once_unless_the_installation_says_otherwise(self):
        def places(**changes):
            app = next(d for d in self.documents({**VALUES, **changes}) if d['kind'] == 'StatefulSet'
                       and d['metadata']['name'].endswith('-app'))
            worker = next(c for c in app['spec']['template']['spec']['containers'] if c['name'] == 'worker')
            return [e['value'] for e in worker['env'] if e['name'] == 'LUMEN_JOB_CONCURRENCY']

        self.assertEqual(places(), ['3'])
        self.assertEqual(places(jobConcurrency=8), ['8'])
        self.assertEqual(places(extraEnv=[{'name': 'LUMEN_JOB_CONCURRENCY', 'value': '2'}]), ['2'])
        self.assertNotEqual(render({**VALUES, 'jobConcurrency': 17}).returncode, 0)

    def test_render_is_deterministic_and_does_not_generate_credentials(self):
        first, second = render(VALUES), render(VALUES)
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(first.stdout, second.stdout)
        self.assertNotIn('git.example.com', first.stdout)
        self.assertFalse(any(d['kind'] in ('Secret', 'Role', 'ClusterRole', 'RoleBinding',
                                          'ClusterRoleBinding') for d in self.documents()))

    def test_the_native_owner_runs_every_server_process(self):
        app = next(d for d in self.documents() if d['kind'] == 'StatefulSet'
                   and d['metadata']['name'].endswith('-app'))
        pod = app['spec']['template']['spec']
        containers = {c['name']: c for c in pod['containers']}
        native = '/usr/local/bin/lumen-backend'
        self.assertEqual(containers['api']['command'], [native, 'api'])
        self.assertEqual(containers['api']['ports'], [{'name': 'api', 'containerPort': 8090}])
        self.assertEqual(containers['worker']['command'], [native, 'worker'])
        self.assertEqual(containers['worker']['livenessProbe']['exec']['command'], [native, 'worker', '--health'])
        self.assertEqual(containers['code-runtime']['livenessProbe']['exec']['command'],
                         [native, 'code-runtime', '--health'])
        self.assertEqual([c['name'] for c in pod['initContainers']], ['initialize', 'migrate'])
        self.assertEqual(pod['initContainers'][0]['command'], [native, 'chart-init'])
        self.assertEqual(pod['initContainers'][1]['command'], [native, 'migrate'])
        test = next(d for d in self.documents() if d['kind'] == 'Pod')
        self.assertEqual([c['command'] for c in test['spec']['containers']], [
            [native, 'probe', 'http://lumen-test-web/', '--status', '200', '--contains', '<div id="root">'],
            [native, 'probe', 'http://lumen-test-web/api/me', '--status', '401']])
        # No container, init container, probe or test of the chart starts Python, and no script ships with it.
        every = pod['initContainers'] + pod['containers'] + test['spec']['containers']
        commands = [(c.get('command') or []) + (c.get('args') or []) for c in every]
        commands += [probe['exec']['command'] for c in every
                     for probe in (c.get('livenessProbe'), c.get('readinessProbe'), c.get('startupProbe'))
                     if probe and 'exec' in probe]
        self.assertFalse([word for command in commands for word in command if 'python' in word.lower()])
        self.assertFalse(any(command[0] != native for command in commands if command))
        self.assertFalse(any(d['kind'] == 'ConfigMap' for d in self.documents()))
        self.assertNotIn('python', render(VALUES).stdout.lower())
        self.assertFalse(list((CHART / 'files').glob('*')))
        scratch = next(v for v in pod['volumes'] if v['name'] == 'compose-scratch')
        self.assertEqual(scratch['emptyDir']['medium'], 'Memory')

    def test_code_never_gets_database_master_key_or_unrelated_data(self):
        app = next(d for d in self.documents() if d['kind'] == 'StatefulSet'
                   and d['metadata']['name'].endswith('-app'))
        pod = app['spec']['template']['spec']
        containers = {c['name']: c for c in pod['containers']}
        self.assertFalse(pod['automountServiceAccountToken'])
        self.assertEqual(pod['securityContext']['seccompProfile']['type'], 'RuntimeDefault')
        for c in containers.values():
            self.assertFalse(c['securityContext']['allowPrivilegeEscalation'])
            self.assertTrue(c['securityContext']['readOnlyRootFilesystem'])
            self.assertNotIn('privileged', c['securityContext'])
        for role in ('api', 'worker'):
            env = {e['name']: e for e in containers[role]['env']}
            for name in ('PGPASSWORD', 'LUMEN_SECRET_KEY', 'LUMEN_SETUP_TOKEN'):
                self.assertEqual(env[name]['valueFrom']['secretKeyRef']['name'], 'lumen-test-secrets')
            self.assertNotIn('password', env['LUMEN_DATABASE_URL']['value'])
        code = containers['code-runtime']
        self.assertEqual({e['name'] for e in code['env']},
                         {'LUMEN_CODE_ROOT', 'LUMEN_CODE_RUNTIME_TOKEN_FILE'})
        self.assertEqual({m['mountPath'] for m in code['volumeMounts']},
                         {'/code-projects', '/runtime-key', '/tmp'})
        self.assertTrue(next(m for m in code['volumeMounts']
                             if m['mountPath'] == '/runtime-key')['readOnly'])
        self.assertFalse(any('hostPath' in v for v in pod['volumes']))
        self.assertEqual(containers['web']['env'][-1]['value'], '127.0.0.1:8090')

    def test_data_survives_uninstall_and_backends_are_internal(self):
        docs = self.documents()
        pvcs = [d for d in docs if d['kind'] == 'PersistentVolumeClaim']
        self.assertEqual(len(pvcs), 3)
        self.assertTrue(all(d['metadata']['annotations']['helm.sh/resource-policy'] == 'keep'
                            for d in pvcs))
        self.assertTrue(all(d['spec']['type'] == 'ClusterIP'
                            for d in docs if d['kind'] == 'Service'))
        policies = [d for d in docs if d['kind'] == 'NetworkPolicy']
        self.assertEqual(len(policies), 2)
        for policy in policies:
            source = policy['spec']['ingress'][0]['from'][0]['podSelector']['matchLabels']
            self.assertEqual(source['app.kubernetes.io/instance'], 'lumen-test')
            self.assertEqual(source['app.kubernetes.io/component'], 'app')

    def test_origin_selects_ingress_host_and_tls_without_hardcoded_domain(self):
        ingress = next(d for d in self.documents() if d['kind'] == 'Ingress')
        self.assertEqual(ingress['spec']['rules'][0]['host'], 'lumen.example.invalid')
        self.assertEqual(ingress['spec']['tls'][0]['hosts'], ['lumen.example.invalid'])
        values = copy.deepcopy(VALUES)
        values['ingress'] = {'enabled': True}
        values.update(ingress={'enabled': False})
        values['server'] = {'origin': 'http://localhost:18080', 'cookieSecure': False}
        docs = self.documents(values)
        self.assertFalse(any(d['kind'] == 'Ingress' for d in docs))

    def test_long_release_names_and_operator_placement_are_valid(self):
        values = copy.deepcopy(VALUES)
        values['tolerations'] = [{'key': 'lumen', 'operator': 'Exists', 'effect': 'NoSchedule'}]
        values['affinity'] = {'nodeAffinity': {'preferredDuringSchedulingIgnoredDuringExecution': []}}
        for d in self.documents(values):
            if d['kind'] in ('StatefulSet', 'Deployment'):
                pod = d['spec']['template']['spec']
                self.assertEqual(pod['tolerations'], values['tolerations'])
                self.assertEqual(pod['affinity'], values['affinity'])
        result = render(values, 'a' * 53)
        self.assertEqual(result.returncode, 0, result.stderr)
        for d in yaml.safe_load_all(result.stdout):
            if d:
                self.assertLessEqual(len(d['metadata']['name']), 63)

    def test_preview_is_separate_and_managed_env_cannot_be_duplicated(self):
        values = copy.deepcopy(VALUES)
        values['ingress'] = {'enabled': True}
        values['server']['previewOrigin'] = 'https://preview.example.invalid'
        ingress = next(d for d in self.documents(values) if d['kind'] == 'Ingress')
        self.assertEqual(ingress['spec']['rules'][1]['host'], '*.preview.example.invalid')
        self.assertIn('*.preview.example.invalid', ingress['spec']['tls'][0]['hosts'])
        values['server']['origin'] = 'http://lumen.example.invalid'
        ingress = next(d for d in self.documents(values) if d['kind'] == 'Ingress')
        self.assertEqual(ingress['spec']['tls'][0]['hosts'], ['*.preview.example.invalid'])
        values['server']['origin'] = VALUES['server']['origin']
        values['server']['previewOrigin'] = values['server']['origin']
        result = render(values)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('different hostname', result.stderr)
        values = copy.deepcopy(VALUES)
        values['extraEnv'] = [{'name': 'LUMEN_SECRET_KEY', 'value': 'must-not-be-used'}]
        self.assertNotEqual(render(values).returncode, 0)


if __name__ == '__main__':
    unittest.main()
