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
    return config

def outputs():
    source = synthetic_profile.outputs()
    registry = json.loads(source['config/synthetic/services.json'])
    targets = {
        'diddifree-id': ('DiddiFreeID team', 'diddi-auth-app-1:8000', '/metrics', '/health/ready'),
        'diddisend': ('DiddiSend team', 'diddisend-backend-api-1:8000', '/internal/metrics', '/ready'),
        'diddifood': ('diddifood team', 'diddifood-backend-api-1:8000', '/metrics', '/health/ready'),
    }
    for service in registry['services']:
        if service['id'] in ('diddigo', 'diddipay', 'diddifood'):
            service['otlp']['enabled'] = True
            service['owner'] = service['id'] + ' team'
        if service['id'] not in targets:
            continue
        owner, host, metrics, health = targets[service['id']]
        service.update(owner=owner, state='inventoried')
        service['otlp']['enabled'] = True
        service['health'] = dict(enabled=True, url='http://' + host + health, isolated_network=True)
        service['metrics'].update(enabled=service['id'] in ('diddisend', 'diddifood'), url='http://' + host + metrics, isolated_network=True)
    # Public endpoints explicitly authorized for the staging MVP.
    public_metrics = {
        'diddifree-id': (18010, '/metrics'),
        'diddigo': (18000, '/metrics'),
        'diddipay': (48213, '/internal/metrics'),
        'diddicomms': (8040, '/internal/metrics'),
    }
    for service in registry['services']:
        if service['id'] in public_metrics:
            port, path = public_metrics[service['id']]
            service['owner'] = service['id'] + ' team'
            service['metrics'].update(enabled=True, auth='bearer',
                url='http://169.58.70.37:' + str(port) + path,
                isolated_network=False, public_http_mvp=True)
    identity = next(s for s in registry['services'] if s['id'] == 'diddifree-id')
    identity['logs'] = {
        'enabled': True, 'otp_policy': 'allow-staging',
        'sources': [{'path': '/var/log/diddifree/observability-' + component + '.jsonl',
                     'component': component} for component in ('api', 'worker')],
    }
    registry['services'].append({
        'id':'diddishop', 'name':'diddishop', 'environment':'staging',
        'deployment_id':'diddishop-staging', 'component':'api', 'owner':'DiddiShop team',
        'state':'inventoried', 'evidence':[],
        'otlp':{'enabled':True}, 'metrics':{'enabled':False,'auth':'bearer'},
        'logs':{'enabled':False}, 'health':{'enabled':False},
    })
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
