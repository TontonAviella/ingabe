import EditableTitle from '@/components/EditableTitle';
import { MapPlace } from '@/components/MapPlace';
import { ShareProject } from '@/components/ShareProject';
import { useMayEdit } from '@/lib/mayEdit';

/** Which farm this is, where it is, and who else may see it: always in view, at the top of the map. Until 2026-12-21 the
 * name and Share were inside Layers, and the place was gone when the borders were off. */
export function MapHeader({ projectId, title, place }: { projectId: string; title?: string; place: string[] }) {
  const mayEdit = useMayEdit();
  return (
    <header className="absolute top-3 left-3 z-20 flex max-w-[calc(100%-5.25rem)] items-center sideways:max-w-[calc(100%-21.5rem)] gap-2 rounded-[14px] sm:gap-4 border border-line bg-panel/95 py-2 pr-2.5 pl-3.5 text-fg shadow-md">
      <div className="flex min-w-0 flex-col gap-0.5">
        {mayEdit ? (
          <h1 className="m-0">
            <EditableTitle
              projectId={projectId}
              title={title}
              placeholder="Name this map"
              // taller than its line, so that a finger finds it
              className="!text-[15px] field-sizing-content -my-3.5 max-w-full py-3.5 text-ellipsis pointer-fine:-my-2.5 pointer-fine:py-2.5"
            />
          </h1>
        ) : (
          <h1 className="m-0 truncate text-[15px] font-semibold">{title}</h1>
        )}
        <MapPlace names={place} />
      </div>
      {mayEdit && <ShareProject projectId={projectId} />}
    </header>
  );
}
