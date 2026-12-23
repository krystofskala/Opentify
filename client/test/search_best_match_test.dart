import 'package:flutter_test/flutter_test.dart';
import 'package:opentify_client/features/search/search_screen.dart';

void main() {
  test('interpret se shodným jménem jde nahoru', () {
    expect(bestMatch('radiohead', 'Radiohead', 'OK Computer'), SearchBest.artist);
    expect(bestMatch('cechomor', 'Čechomor', null), SearchBest.artist);
  });

  test('album se shodným názvem, jinak skladby', () {
    expect(bestMatch('ok computer', 'Radiohead', 'OK Computer'), SearchBest.album);
    expect(bestMatch('karma police', 'Radiohead', 'OK Computer'), SearchBest.none);
    expect(bestMatch('  ', 'Radiohead', null), SearchBest.none);
  });
}
