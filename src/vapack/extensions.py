from copy import deepcopy

import numpy as np
import numpy.typing as npt

from vapack.types import Ion, Ions, Poscar  # type: ignore


def translate(ions: Ions, r: npt.NDArray[np.float64]) -> Ions:
    """
    Translate the given selection along the x, y, or z dimension.
    """
    ions_t = deepcopy(ions)
    r = np.array(r)
    for i, _ in enumerate(ions_t):
        ions_t[i].position += r
    return ions_t


def get_neighbors(
    poscar: Poscar,
    index: int,
    radius: float,
    mode: str | None = None,
    periodic: bool = True,
) -> Ions:
    """
    Return a list of all ions that lie within a sphere around the ion identified by index.
    """

    poscar = deepcopy(poscar)
    mode = poscar.mode if mode is None else mode
    converted = False
    if mode[0].lower() != poscar.mode[0].lower():
        converted = True
        poscar._toggle_mode()

    # TODO: Type hinting with 'center'
    center = poscar.ions[index].position
    selection = get_select_sphere(poscar, center, radius, mode, periodic)  # type: ignore
    # Remove the focused ion from the neighbors list
    # This is used since the Ions object does not support "popping" by poscar index
    # (at the time of writing)
    for i, (_, ion) in enumerate(selection):  # type: ignore
        if np.allclose(ion.position, center, rtol=0.01):
            selection.pop(i)

    # If the original POSCAR was converted, undo that conversion on the list
    if converted and poscar.is_cartesian():
        # Reverting from cartesian to direct
        A = poscar.lattice.transpose()
        Ainv = np.linalg.inv(A)
        for i, (_, ion) in enumerate(selection):  # type: ignore
            selection[i]._apply_transformation(Ainv)
    elif converted and poscar.is_direct():
        # Reverting from direct to cartesian
        A = poscar.lattice.transpose()
        for i, (_, ion) in enumerate(selection):  # type: ignore
            selection[i]._apply_transformation(A)

    return selection


def get_select_sphere(
    poscar: Poscar,
    center: npt.NDArray[np.float64],
    radius: float,
    mode: str | None = None,
    periodic: bool = True,
) -> Ions:
    """
    Return a list of all the ions that fall within a sphere centered at any point in the cell.
    If used in direct coordinates, the sphere gets distorted with the shape of the lattice.
    Make of that what you will.
    """
    poscar = deepcopy(poscar)
    center = np.array(center)

    # Check the mode and convert if needed
    mode = poscar.mode if mode is None else mode
    converted = False
    if poscar.mode[0].lower() != mode[0].lower():
        poscar._toggle_mode()
        converted = True

    # If periodic, center the cell around the point
    if periodic:
        poscar = get_centered_around(poscar, center, mode)

    # Iterate through each ion in the poscar and check the distance from the center
    # Populate an Ions list with all that reside within
    selection_temp: list[tuple[Ion, int]] = []
    for i, ion in poscar.ions:
        d2 = ((ion.position - center) ** 2).sum()
        if d2 <= radius*radius:
            selection_temp.append((ion, i))
    selection = Ions([i[0] for i in selection_temp], [i[1] for i in selection_temp])

    # If the poscar was converted, reconvert the ions positions
    # Case of converting from cartesian to direct
    if converted and poscar.mode == "Cartesian":
        A = poscar.lattice.transpose()
        Ainv = np.linalg.inv(A)
        for i, _ in enumerate(selection):
            selection[i]._apply_transformation(Ainv)
    # Case of converting from direct to cartesian
    elif converted and poscar.mode == "Direct":
        A = poscar.lattice.transpose()
        for i, _ in enumerate(selection):
            selection[i]._apply_transformation(A)
    return selection


def get_select_box(
    poscar: Poscar,
    x_range: list[float] | None = None,
    y_range: list[float] | None = None,
    z_range: list[float] | None = None,
    mode: str | None = None,
) -> Ions:
    # If mode was not set, grab it automatically
    poscar_cp = deepcopy(poscar)
    mode = poscar_cp.mode if mode is None else mode

    # Convert the POSCAR to the correct mode if necessary
    converted = False
    if poscar_cp.mode[0].lower() != mode[0].lower():
        poscar_cp._toggle_mode()
        converted = True

    # Add ions that reside within box to selection list
    selection, indices = [], []
    for i, ion in poscar_cp.ions:
        if (
            (x_range is None or (x_range[0] <= ion.position[0] <= x_range[1]))
            and (y_range is None or (y_range[0] <= ion.position[1] <= y_range[1]))
            and (z_range is None or (z_range[0] <= ion.position[2] <= z_range[1]))
        ):
            indices.append(i)
            selection.append(ion)

    # Reconvert the POSCAR if necessary
    if converted:
        poscar_cp._toggle_mode()

    return Ions(selection, indices)


def get_centered_around(
    poscar: Poscar, point: npt.NDArray[np.float64], mode: str = "Direct"
) -> Poscar:
    # Create a copy of the poscar
    poscar_cp = deepcopy(poscar)
    # Convert to direct if needed. It's far easier to work in direct here.
    converted = False
    if poscar_cp.is_cartesian():
        poscar_cp._convert_to_direct()
        converted = True
    # Make sure the point is a numpy array for math
    if type(point) is not npt.NDArray:
        point = np.array(point)
    if np.size(point) != 3:
        raise RuntimeError(
            f"Centering around point {point} is ambiguous without 3 dimensions"
        )
    # If asked to work in a cartesian, convert the point to direct
    if mode[0].lower() == "c":
        A = poscar.lattice.transpose()
        Ainv = np.linalg.inv(A)
        point = Ainv @ point

    # Make sure everything is "inside" the cell
    poscar_cp._constrain()
    # If something is more than 0.5*lattice vector away,
    # either add or subtract to retrieve the appropriate image
    for i, ion in poscar_cp.ions:
        c = ion.position - point
        c = -1 * np.array(np.abs(c) > 0.5, dtype=int) * np.sign(c)
        poscar_cp.ions[i].position += c

    # Reconvert if needed
    if converted:
        poscar_cp._toggle_mode()

    return poscar_cp


def get_select_chain(
    poscar: Poscar,
    start_index: int,
    jump_distance: float = 1.0,
    extent: int | float = np.inf,
    species_blacklist: list[str] = [],
    index_blacklist: list[int] = [],
    hydrogen_termination: bool = True,
) -> Ions:
    species_blacklist = [s.lower() for s in species_blacklist]

    # Initial quantities
    jump_distance2 = jump_distance**2
    selection = Ions([poscar.ions[start_index]], [start_index])
    jumps = [0]

    # TODO: For some reason Pyright is being stupid and thinks
    # the Ions iterator is an iterator in Ion. Am  I accidentally tricking
    # it somehow?

    # From the selected ion, find neighbors in range
    first_hydrogen = True
    for (i, selected_ion), jump in zip(selection, jumps):  # type: ignore
        if jump >= extent:
            continue
        if (
            hydrogen_termination
            and not (first_hydrogen)
            and selected_ion.species == "H"
        ):
            continue
        poscar_cp = get_centered_around(poscar, selected_ion.position)
        poscar_cp._convert_to_cartesian()
        for j, ion in poscar_cp.ions:
            if j in selection.indices:
                continue
            if ion.species.lower() in species_blacklist:
                continue
            if j in index_blacklist:
                continue
            if (
                (poscar_cp.ions[i].position - poscar_cp.ions[j].position) ** 2
            ).sum() > jump_distance2:
                continue

            # Append a copy of the original ion
            selection.append(poscar.ions[j])
            selection.indices.append(j)
            # Record how many jumps it took to get here
            jumps.append(jump + 1)

        if first_hydrogen:
            first_hydrogen = False

    return selection

def map_ions(
    poscar_a: Poscar,
    poscar_b: Poscar,
    manual_map: dict[float: float] | None = None,
    high_c_cutoff: float = 0.5, # Ångstrom
    detailed: bool = False, # Sort the matches into high and low confidence groups
    mode: str = "Cartesian"
) -> dict | tuple[dict,dict]:

    poscar_a = deepcopy(poscar_a)
    poscar_b = deepcopy(poscar_b)

    if mode.lower()[0] == "c":
        poscar_a._convert_to_cartesian()
        poscar_b._convert_to_cartesian()

    elif mode.lower()[0] == "d":
        poscar_a._convert_to_direct()
        poscar_b._convert_to_direct()

    else:
        raise RuntimeError("Unknown mode selected")
    
    high_c_matches = dict()
    low_c_matches = dict()

    # For each ion in a, find its equivalent in b
    for i_a, ion_a in poscar_a.ions:
        # If this ion is manually specified, continue
        if i_a in list(manual_map.keys()):
            continue
        # Start by getting the shortest distances of the b ions to the a ion
        poscar_b_centered = get_centered_around(poscar_b, ion_a.position, poscar_a.mode)
        
        # Then, filter it to ions of the same species
        filtered_ions = Ions()
        filtered_indices = []
        for i_b, ion_b in poscar_b_centered.ions:
            # Skip if the species differs
            if ion_b.species != ion_a.species:
                continue
            # Skip if manually specified
            if i_b in list(manual_map.values()):
                continue
            filtered_ions.append(ion_b, i_b)
            filtered_indices.append(i_b)

        copy_filtered_ions = list(filtered_ions)
        copy_filtered_indices = list(filtered_indices)
        
        # Then, find distance from the filtered b ions to the a ion
        ion_delta_d = []
        ion_index = []
        for i_b, (_, ion_b) in zip(filtered_indices, filtered_ions):
            ion_delta_d.append(np.sqrt(np.sum((ion_a.position-ion_b.position)**2)))
            ion_index.append(i_b)

        # The one with the shortest distance is likely the match, but see if it falls
        # under a certain length to be more certain, these will be high confidence matches
        lowest_delta_d = min(ion_delta_d)
        lowest_delta_i = ion_index[ion_delta_d.index(lowest_delta_d)]

        if lowest_delta_d <= high_c_cutoff:
            high_c_matches[i_a] = lowest_delta_i

        # If it's over the limit, add it to the low confidence matches
        # These have lower confidence and will likely benefit from manual intervention
        else:
            low_c_matches[i_a] = lowest_delta_i

    # Apply any manual mappings
    if manual_map is not None:
        for ia, ib in manual_map.items():
            low_c_matches[ia] = ib

    # Create a combined list
    # This is guaranteed to not overwrite values, since the key always indexes upwards
    all_matches = high_c_matches | low_c_matches

    # Sanity checks
    # Only one mapping per ion
    duplicate_mappings_warning = False
    duplicate_mappings_receiving_ion = []
    for j,_ in poscar_b.ions:
        if list(all_matches.values()).count(j) == 1:
            continue
        duplicate_mappings_warning = True
        duplicate_mappings_receiving_ion.append(j)

    # Missing mappings
    missing_mappings_b = []
    if duplicate_mappings_warning:
        for j, _ in poscar_b.ions:
            if j not in list(all_matches.values()):
                missing_mappings_b.append(j)
    
    # Species changing
    species_change_warning = False
    species_change_pairs = []
    for ia, ib in all_matches.items():
        if poscar_a.ions[ia].species == poscar_b.ions[ib].species:
            continue
        species_change_warning = True
        species_change_pairs.append((ia, ib))

    if duplicate_mappings_warning:
        err_str = "WARNING: Duplicate mappings for:\n"
        for j in duplicate_mappings_receiving_ion:
            for ia, ib in all_matches.items():
                if j == ib:
                    err_str += f"{ia}: {ib}\n"
        if len(missing_mappings_b) > 0:
            err_str += "WARNING: Missing mappings in final state for:\n"
            for i in missing_mappings_b:
                err_str += str(i) + '\n'
        raise RuntimeError(err_str)

    if not detailed:
        return all_matches
    else:
        return (high_c_matches, low_c_matches)
    
def reorder_ions(poscar, ion_map) -> Poscar:
    poscar_copy = deepcopy(poscar)
    first_ion = None
    for ia, ib in ion_map.items():
        if ia == ib:
            continue
        if poscar.ions[ia].species != poscar_copy.ions[ib].species:
            raise RuntimeError("WARNING: Reordering will change ion species!")
        poscar.ions[ia] = poscar_copy.ions[ib]
    # Re-write the entire ion index
    poscar.ions.indices = list(range(len(poscar.ions)))