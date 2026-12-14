/**
 * Loads what the relations graph is built from: every department and dataset
 * the viewer may see, plus column names for the datasets they may open.
 * Guests (and locked datasets) contribute names and descriptions only.
 */
import { useQuery } from "@tanstack/react-query";
import { getDataset, listDatasets, listDepartments, type DatasetCard } from "../api/registry";
import { useAuth } from "../contexts/AuthContext";

const COLUMN_FETCH_CONCURRENCY = 6;

async function withColumns(cards: DatasetCard[]): Promise<DatasetCard[]> {
  const out = [...cards];
  const open = cards
    .map((card, index) => ({ card, index }))
    .filter(({ card }) => !card.locked && (card.tables?.length ?? 0) > 0);
  let next = 0;
  const worker = async () => {
    while (next < open.length) {
      const { card, index } = open[next++];
      try {
        out[index] = await getDataset(card.dataset);
      } catch {
        // Keep the list card: names and description still count as evidence.
      }
    }
  };
  await Promise.all(Array.from({ length: COLUMN_FETCH_CONCURRENCY }, worker));
  return out;
}

export function useRelationsData() {
  // What a viewer may see depends on who they are: refetch when that changes.
  const { user } = useAuth();
  const viewer = user ? `${user.id}:${user.role}:${user.department ?? ""}` : "guest";
  const departments = useQuery({ queryKey: ["relations-departments", viewer], queryFn: listDepartments });
  const datasets = useQuery({
    queryKey: ["relations-datasets", viewer],
    queryFn: async () => withColumns((await listDatasets({ size: 1000 })).items),
  });
  return {
    departments: departments.data?.items ?? [],
    datasets: datasets.data ?? [],
    isLoading: departments.isLoading || datasets.isLoading,
    error: departments.error ?? datasets.error,
    refetch: () => {
      departments.refetch();
      datasets.refetch();
    },
  };
}
