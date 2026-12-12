import 'package:ev_sharegrid/data/benchmark.dart';
import 'package:flutter_test/flutter_test.dart';

void main() {
  test('reads measured database rows when the backend has no report file', () {
    final rows = BenchmarkPoint.parse({
      'source': 'benchmark_result',
      'count': 1,
      'results': [
        {
          'scenario_id': 'SC-1000',
          'algorithm': 'LLF',
          'repeat_no': 2,
          'metrics_json':
              '{"active_requests":1000,"on_time_rate":0.92,"total_shortfall_kwh":4.5,"solve_ms":2.75,"status":"FEASIBLE"}',
        },
      ],
    });

    expect(rows, hasLength(1));
    expect(rows.single.milestone, '1000');
    expect(rows.single.requestedAlgorithm, 'LLF');
    expect(rows.single.actualAlgorithms, isEmpty);
    expect(rows.single.variant, 'Lượt 2');
    expect(rows.single.metrics.onTimeRate, 0.92);
    expect(rows.single.metrics.shortfallKwh, 4.5);
    expect(rows.single.metrics.solveMs, 2.75);
    expect(rows.single.metrics.status, 'FEASIBLE');
  });

  test('report file milestones carry the scenario name and legacy variant', () {
    final rows = BenchmarkPoint.parse({
      'source': 'benchmark_real.json',
      'data': {
        'seed': 42,
        'milestones': [
          {
            'name': 'overnight_r080_s42',
            'request_count': 396,
            'tariffs': [
              {
                'tariff': 'TOU',
                'algorithms': [
                  {
                    'requested_algorithm': 'LLF',
                    'actual_algorithms': ['LLF'],
                    'variant': 'LLF cũ (trước EV-N04), 0a8d419',
                    'status': 'FEASIBLE',
                    'solve_ms': 12.5,
                    'kpi': {'total_shortfall_kwh': 3.0},
                  },
                ],
              },
            ],
          },
        ],
      },
    });

    expect(rows.single.milestone, '396');
    expect(rows.single.scenarioName, 'overnight_r080_s42');
    expect(rows.single.variant, 'LLF cũ (trước EV-N04), 0a8d419');
    expect(rows.single.metrics.shortfallKwh, 3.0);
  });

  test('empty benchmark history stays empty', () {
    expect(
      BenchmarkPoint.parse({'source': 'benchmark_result', 'results': []}),
      isEmpty,
    );
  });
}
