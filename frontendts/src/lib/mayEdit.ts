import { createContext, useContext } from 'react';

/** Whether the person looking may change this map: its owner and its editors may, a viewer only looks. The server
 * decides (ProjectResponse.can_edit) and refuses anything else; the page shows no button that would be refused. */
export const MayEdit = createContext(true);

export const useMayEdit = () => useContext(MayEdit);
