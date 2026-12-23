import 'package:flutter_test/flutter_test.dart';
import 'package:opentify_client/widgets/track_collection.dart';

void main() {
  test('Č, Š, Ž se řadí ke svým písmenům, ne za Z (OA1-03-2)', () {
    final names = ['Žlutý pes', 'Zebra', 'Čechomor', 'Abba', 'Šum svistu', 'Cocotte', 'Sto zvířat'];
    names.sort(compareNames);
    expect(names, ['Abba', 'Čechomor', 'Cocotte', 'Sto zvířat', 'Šum svistu', 'Zebra', 'Žlutý pes']);
  });

  test('velikost písmen nerozhoduje, shoda podle původního textu', () {
    expect(compareNames('abba', 'ABBA'), isNot(0));
    expect(compareNames('beatles', 'ABBA'), greaterThan(0));
  });

  test('další evropská písmena jako na serveru', () {
    expect(compareNames('Łona', 'Mika') < 0, isTrue);
    expect(compareNames('Ñu', 'Oasis') < 0, isTrue);
  });
}
