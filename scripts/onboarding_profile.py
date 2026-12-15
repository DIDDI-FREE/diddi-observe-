"""Prepare only the authorized sources, without claiming producer readiness."""
import json
from pathlib import Path
import sys
import yaml
import render
import synthetic_profile

ROOT = Path(__file__).resolve().parents[1]

def prometheus_with_redis(registry):
    """Shared Redis exporters are unauthenticated: scrape them only over the private
    diddi-general-redis network, outside the bearer-authenticated registry loop."""
    config = render.prometheus(registry)
    for component, host in (('redis-events', 'diddi-general-redis-staging-redis-events-exporter-1'),
                            ('redis-cache', 'diddi-general-redis-staging-redis-cache-exporter-1')):
        config['scrape_configs'].append({
            'job_name': 'service-diddi-general-redis-' + component[6:],
            'metrics_path': '/metrics', 'sample_limit': 20000,
            'static_configs': [{'targets': [host + ':9121'], 'labels': {
                'service_name': 'diddi-general-redis', 'environment': 'staging',
                'deployment_id': 'diddi-general-redis-staging', 'component': component}}]})
    # The Support outbox worker serves metrics without auth (prometheus_client), only on
    # the private diddi-support_default network; never published on the host (ticket 207).
    config['scrape_configs'].append({
        'job_name': 'service-diddisupport-worker',
        'metrics_path': '/metrics', 'sample_limit': 20000,
        'static_configs': [{'targets': ['diddi-support-support-outbox-worker-1:9105'], 'labels': {
            'service_name': 'diddisupport', 'environment': 'staging',
            'deployment_id': 'diddisupport-staging', 'component': 'worker'}}]})
    return config

# Every module is collected on its public HTTPS name (certificate verified).
# id: (host, readiness path, metrics path or None until the module has an authenticated one)
TARGETS = {
    'diddifree-id': ('auth-staging.diddifree.com', '/health/ready', '/metrics'),
    'diddigo': ('go-staging.diddifree.com', '/ready', '/metrics'),
    'diddisend': ('diddisend-api-staging.diddifree.com', '/ready', '/internal/metrics'),
    'diddipay': ('pay-api-staging.diddifree.com', '/payfund/v1/ready', '/internal/metrics'),
    'diddicomms': ('diddi-comm-staging.diddifree.com', '/ready', '/internal/metrics'),
    'diddifood': ('diddifood-backend-staging.diddifree.com', '/health/ready', '/metrics'),
    'diddifree-backoffice': ('admin-staging.diddifree.com', '/api/health/ready', '/metrics'),
    'diddifiles': ('diddifiles.diddifree.com', '/health/ready', '/metrics'),
    'diddisupport': ('support-backend-staging.diddifree.com', '/health/ready', '/metrics'),
    'diddimap': ('abidjanmaps-backend-staging.diddifree.com', '/api/v1/health', None),
    'diddishop': ('diddishop-backend.diddifree.com', '/ready', None),
    'diddirewards': ('diddi-rewards-staging.diddifree.com', '/ready', '/internal/metrics'),
}
# Each of these needs its own key in OTLP_PASSWORDS_JSON, or the stack does not start.
OTLP_SOURCES = ('diddifree-id', 'diddigo', 'diddisend', 'diddipay', 'diddifood',
                'diddifree-backoffice', 'diddishop', 'diddirewards',
                'diddisupport', 'diddicomms', 'diddifiles')

def appended(service_id, name):
    # Appended after the base registry so existing Alloy receiver ports do not move.
    return {
        'id': service_id, 'name': service_id, 'environment': 'staging',
        'deployment_id': service_id + '-staging', 'component': 'api', 'owner': name + ' team',
        'state': 'inventoried', 'evidence': [],
        'otlp': {'enabled': False}, 'metrics': {'enabled': False, 'auth': 'bearer'},
        'logs': {'enabled': False}, 'health': {'enabled': False},
    }

def outputs():
    source = synthetic_profile.outputs()
    registry = json.loads(source['config/synthetic/services.json'])
    registry['services'] += [appended('diddishop', 'DiddiShop'), appended('diddirewards', 'DiddiRewards')]
    for service in registry['services']:
        if service['id'] not in TARGETS:
            continue
        host, ready, metrics = TARGETS[service['id']]
        service['owner'] = service['owner'] or service['id'] + ' team'
        service['otlp']['enabled'] = service['id'] in OTLP_SOURCES
        service['health'] = dict(enabled=True, url='https://' + host + ready)
        if metrics:
            service['metrics'].update(enabled=True, auth='bearer', url='https://' + host + metrics)
    identity = next(s for s in registry['services'] if s['id'] == 'diddifree-id')
    identity['logs'] = {
        'enabled': True, 'otp_policy': 'allow-staging',
        'sources': [{'path': '/var/log/diddifree/observability-' + component + '.jsonl',
                     'component': component} for component in ('api', 'worker')],
    }
    render.validate(registry)
    # Retain the authenticated synthetic exercise route used by the smoke test.
    nginx = render.nginx(registry)
    pilot = source['config/synthetic/nginx.conf']
    location = pilot[pilot.index('    location = /synthetic-test'):pilot.index('    location /otlp/')]
    nginx = nginx.replace('    location /otlp/', location + '    location /otlp/')
    # MVP ingestion listener; Portainer publishes this on host port 19480.
    routes = nginx[nginx.index('    location = /otlp/'):nginx.index('    location = /synthetic-test')]
    private = '  server {\n    listen 8080;\n' + routes + '    location / { return 404; }\n  }\n'
    nginx = nginx.rsplit('}', 1)[0] + private + '}\n'
    result = {
        'config/onboarding/services.json': json.dumps(registry, indent=2) + '\n',
        'config/onboarding/prometheus.yaml': yaml.safe_dump(prometheus_with_redis(registry), sort_keys=False),
        'config/onboarding/config.alloy': render.alloy(registry),
        'config/onboarding/nginx.conf': nginx,
    }
    # Shared source networks also contain services named alloy/prometheus/etc.
    # Qualify central targets for this fixed-name remote deployment.
    for path in ('config/onboarding/nginx.conf', 'config/onboarding/prometheus.yaml'):
        for name in ('alloy','grafana','prometheus','loki','tempo','registry','blackbox','synthetic'):
            result[path] = result[path].replace(name + ':', 'diddi-observe-' + name + '-1:')
    return result

if __name__ == '__main__':
    for name, content in outputs().items():
        path = ROOT / name
        if '--check' in sys.argv:
            assert path.read_text() == content, 'Stale ' + name
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding='utf-8', newline='\n')
