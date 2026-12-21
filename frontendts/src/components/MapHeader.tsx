import EditableTitle from '@/components/EditableTitle';
import { MapPlace } from '@/components/MapPlace';
import { ShareProject } from '@/components/ShareProject';

/** Which farm this is, where it is, and who else may see it: always in view, at the top of the map. Until 2026-12-21 the
 * name and Share were inside Layers, and the place was gone when the borders were off. */
export function MapHeader({ projectId, title, place }: { projectId: string; title?: string; place: string[] }) {
  return (
    <header className="absolute top-3 left-3 z-20 flex max-w-[calc(100%-5.25rem)] items-center gap-4 rounded-[14px] border border-line bg-panel/95 py-2 pr-2.5 pl-3.5 text-fg shadow-md">
      <div className="flex min-w-0 flex-col gap-0.5">
        <EditableTitle
          projectId={projectId}
          title={title}
          placeholder="Name this map"
          className="!text-[15px] field-sizing-content max-w-full"
        />
        <MapPlace names={place} />
      </div>
      <ShareProject projectId={projectId} />
    </header>
  );
}
