import React, { useEffect, useState } from 'react';
import { ActivityIndicator, StyleSheet, Text, View } from 'react-native';
import QRCode from 'react-native-qrcode-svg';
import { Card, Screen, text } from '../../components/ui/kit';
import { colors, theme } from '../../constants/theme';
import { useAuth } from '../AuthContext';

export default function QRCodeScreen() {
  const { apiFetch, currentUser } = useAuth();
  const [qrValue, setQrValue] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let active = true;

    const loadQr = async () => {
      if (!currentUser) {
        if (active) {
          setQrValue(null);
          setError('Logg inn for å se din QR-kode.');
          setLoading(false);
        }
        return;
      }

      try {
        const response = await apiFetch('/api/qrcodes/');
        if (!response.ok) {
          throw new Error('Failed to load QR code');
        }

        const payload = await response.json();
        const record = Array.isArray(payload) ? payload[0] : payload;

        if (record?.data) {
          if (active) {
            setQrValue(record.data as string);
            setError(null);
          }
        } else if (active) {
          setError('Ingen QR-kode tilgjengelig for denne kontoen ennå.');
        }
      } catch (err) {
        console.error('Failed to fetch QR code', err);
        if (active) {
          setError('Kunne ikke laste QR-koden. Dra for å oppdatere eller prøv igjen senere.');
        }
      } finally {
        if (active) setLoading(false);
      }
    };

    loadQr();

    return () => {
      active = false;
    };
  }, [apiFetch, currentUser]);

  return (
    <Screen title="Min QR" subtitle="Vis koden til en ansvarlig for å sjekke inn">
      <Card style={styles.card}>
        {loading && <ActivityIndicator size="large" color={theme.primary} />}
        {!loading && qrValue && (
          <View style={styles.qrWrapper}>
            <QRCode value={qrValue} size={220} color={theme.primaryDark} />
          </View>
        )}
        {!loading && !qrValue && <Text style={text.error}>{error ?? 'Ingen QR-kode tilgjengelig.'}</Text>}
        {!loading && qrValue && <Text style={text.muted}>{currentUser?.email}</Text>}
      </Card>
    </Screen>
  );
}

const styles = StyleSheet.create({
  card: { alignItems: 'center', paddingVertical: 28 },
  qrWrapper: { padding: 16, backgroundColor: colors.white, borderRadius: 16 },
});
