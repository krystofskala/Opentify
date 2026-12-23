import 'package:flutter_test/flutter_test.dart';
import 'package:opentify_client/features/home/home_layout_sheet.dart';

void main() {
  test('neuložené pořadí zůstane, nová sekce na své místo (OA1-02-1)', () {
    // Uživatel přesunul "mixes" nahoru, pak přidal žánr "genre:jazz".
    final previous = ['mixes', 'quick', 'recent', 'genre:folk'];
    final fresh = ['quick', 'recent', 'mixes', 'genre:folk', 'genre:jazz'];
    expect(keepLayoutOrder(previous, fresh), ['mixes', 'quick', 'recent', 'genre:folk', 'genre:jazz']);
  });

  test('odebraný žánr vypadne, ostatní pořadí drží', () {
    expect(keepLayoutOrder(['b', 'genre:folk', 'a'], ['a', 'b']), ['b', 'a']);
  });

  test('nová sekce uprostřed se vloží na stejný index', () {
    expect(keepLayoutOrder(['c', 'a'], ['a', 'x', 'c']), ['c', 'x', 'a']);
  });
}
