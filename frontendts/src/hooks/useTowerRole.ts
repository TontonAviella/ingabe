import { apiFetch } from '@mundi/ee';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';
import { isTowerAudience, type TowerAudience } from '@/lib/towerContract';

interface SavedRole {
  audience: string;
  source: 'user' | 'default';
}

const KEY = ['user', 'report-audience'];

/** Who reads about a tower, and picking another (src/services/reader_roles.py): the role picked here, else the one saved on
 * the account, else the owner. It changes which questions come first and what the reader is told to do. Only towers have
 * it: what a farm photo says is written once, for everybody. `enabled` false asks nothing (a panel with nothing to show). */
export function useTowerRole(enabled = true) {
  const queryClient = useQueryClient();
  const [picked, setPicked] = useState<TowerAudience | null>(null);
  const saved = useQuery<SavedRole>({
    queryKey: KEY,
    enabled,
    queryFn: async () => {
      const res = await apiFetch('/api/user/report-audience');
      if (!res.ok) throw new Error('Failed to load the role');
      return res.json();
    },
    staleTime: 5 * 60 * 1000,
  }).data;
  const save = useMutation({
    mutationFn: async (audience: TowerAudience) => {
      const res = await apiFetch('/api/user/report-audience', {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ audience }),
      });
      if (!res.ok) throw new Error((await res.json().catch(() => null))?.detail ?? 'Could not save');
      return (await res.json()) as SavedRole;
    },
    onSuccess: (now) => queryClient.setQueryData(KEY, now),
  });
  const own = saved?.audience ?? null;
  const audience: TowerAudience = picked ?? (isTowerAudience(own) ? own : 'owner');
  const setAudience = (role: TowerAudience) => {
    setPicked(role);
    save.mutate(role);
  };
  return { audience, setAudience };
}
