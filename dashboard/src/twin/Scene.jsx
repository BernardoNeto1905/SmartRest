import { ContactShadows, OrbitControls, RoundedBox } from '@react-three/drei'
import { Canvas, useFrame } from '@react-three/fiber'
import { useRef, useState } from 'react'
import { MathUtils, Vector3 } from 'three'
import { amount, daysLeft, temp } from '../lib/format.js'
import { FRIDGE_STATUS } from '../lib/labels.js'
import { fill, shelve, SHELVES, temperatureColor } from './layout.js'

const HEIGHT = 2.7
const DEPTH = 0.95
const WALL = 0.07
const BASE = 0.42 // espaço do compressor, por baixo das prateleiras
const GAP = 0.9
const STEEL = '#3b3e38'
const BATCH_COLOR = { ok: '#9aa88f', expiring: '#fbb315', expired: '#f18a59', quarantined: '#dc3c3d' }
const SHELF_STEP = (HEIGHT - BASE - WALL) / SHELVES
const still = window.matchMedia('(prefers-reduced-motion: reduce)').matches

const widthOf = (fridge) => (fridge.storage_type === 'fresco' ? 3 : 2)

export default function Scene({ fridges, contents, targets, stateOf, selected, onSelect, highlight }) {
  const total = fridges.reduce((sum, f) => sum + widthOf(f), 0) + GAP * (fridges.length - 1)
  const labels = useRef({})
  const tip = useRef(null)
  const [hovered, setHovered] = useState(null)
  const place = {}
  let x = -total / 2
  for (const f of fridges) {
    place[f.storage_id] = x + widthOf(f) / 2
    x += widthOf(f) + GAP
  }
  return (
    <>
      <Canvas dpr={[1, 1.75]} camera={{ position: [0, 2.5, 7.1], fov: 38 }} aria-label="Modelo 3D dos frigoríficos">
        <hemisphereLight args={['#f4f7ea', '#1b1c19', 1.1]} />
        <directionalLight position={[3, 6, 6]} intensity={1.5} />
        <directionalLight position={[-1, 1.5, 8]} intensity={1.1} />
        {fridges.map((f) => (
          <group key={f.storage_id} position={[place[f.storage_id], 0, 0]}>
            <Fridge fridge={f} batches={contents[f.storage_id] ?? []} targets={targets} stateOf={stateOf}
              selected={selected === f.storage_id} onSelect={() => onSelect(f.storage_id)}
              highlight={hovered?.batch.batch_id ?? highlight}
              onHover={(batch) => setHovered(batch && { batch, x: place[f.storage_id] })} />
            <Anchor at={[0, HEIGHT + 0.72, 0]} element={() => labels.current[f.storage_id]} />
          </group>
        ))}
        {hovered && <Anchor at={[hovered.x, 1.5, DEPTH / 2 + 0.3]} element={() => tip.current} />}
        <ContactShadows position={[0, 0.001, 0]} scale={12} blur={2.4} opacity={0.55} far={3} frames={1} />
        <OrbitControls target={[0, 1.66, 0]} enablePan={false} minDistance={4} maxDistance={10}
          minPolarAngle={0.7} maxPolarAngle={1.55} minAzimuthAngle={-1.1} maxAzimuthAngle={1.1} />
      </Canvas>
      {fridges.map((f) => (
        <div key={f.storage_id} className="twin-anchor" ref={(node) => { labels.current[f.storage_id] = node }}>
          <div className={`twin-label tone-${FRIDGE_STATUS[f.status].tone}`}>
            <strong>{temp(f.temperature_c)}</strong><span>{FRIDGE_STATUS[f.status].label}</span>
          </div>
        </div>
      ))}
      {hovered && (
        <div className="twin-anchor" ref={tip}>
          <div className="twin-tip">
            <b>{hovered.batch.name}</b>
            <span>{amount(hovered.batch.quantity_remaining, hovered.batch.unit)} · {daysLeft(hovered.batch.days_left)}</span>
            <span>{stateOf(hovered.batch).label}</span>
          </div>
        </div>
      )}
    </>
  )
}

const point = new Vector3()

/** Mantém um elemento HTML por cima de um ponto do modelo. */
function Anchor({ at, element }) {
  const ref = useRef(null)
  useFrame(({ camera, size }) => {
    const node = element()
    if (!node) return
    ref.current.getWorldPosition(point).project(camera)
    const left = (point.x + 1) / 2 * size.width
    const top = (1 - point.y) / 2 * size.height
    node.style.transform = `translate(${left.toFixed(1)}px, ${top.toFixed(1)}px) translate(-50%, -50%)`
  })
  return <group ref={ref} position={at} />
}

function Fridge({ fridge, batches, targets, stateOf, selected, onSelect, highlight, onHover }) {
  const width = widthOf(fridge)
  const inside = width - 2 * WALL
  const glow = temperatureColor(fridge)
  const choose = (event) => {
    event.stopPropagation()
    if (event.delta < 5) onSelect() // rodar a câmara não escolhe o frigorífico
  }
  return (
    <group onClick={choose} onPointerLeave={() => onHover(null)}>
      {/* Caixa aberta à frente */}
      <mesh position={[0, HEIGHT / 2, -DEPTH / 2]}>
        <boxGeometry args={[width, HEIGHT, WALL]} />
        <meshStandardMaterial color="#d9ddd2" roughness={0.6} emissive={glow} emissiveIntensity={0.28} />
      </mesh>
      {[-1, 1].map((side) => (
        <mesh key={side} position={[side * (width - WALL) / 2, HEIGHT / 2, 0]}>
          <boxGeometry args={[WALL, HEIGHT, DEPTH]} />
          <meshStandardMaterial color={STEEL} metalness={0.5} roughness={0.45} />
        </mesh>
      ))}
      <RoundedBox args={[width, 0.3, DEPTH + 0.06]} radius={0.04} position={[0, HEIGHT + 0.13, 0]}>
        <meshStandardMaterial color={selected ? '#c5f36b' : STEEL} metalness={0.3} roughness={0.5} />
      </RoundedBox>
      <mesh position={[0, BASE / 2, 0]}>
        <boxGeometry args={[width, BASE, DEPTH]} />
        <meshStandardMaterial color="#2a2c27" metalness={0.4} roughness={0.6} />
      </mesh>
      <Fan running={fridge.compressor_on} broken={fridge.anomaly === 'compressor_failure'} z={DEPTH / 2 + 0.01} />

      {/* Luz interior com a cor da temperatura */}
      <mesh position={[0, HEIGHT - 0.06, DEPTH / 2 - 0.12]}>
        <boxGeometry args={[inside, 0.03, 0.05]} />
        <meshBasicMaterial color={glow} toneMapped={false} />
      </mesh>
      <pointLight position={[0, HEIGHT - 0.5, 0.25]} color={glow} intensity={2.4} distance={3.4} />

      {Array.from({ length: SHELVES }, (_, i) => (
        <mesh key={i} position={[0, BASE + i * SHELF_STEP + 0.01, 0]}>
          <boxGeometry args={[inside, 0.02, DEPTH - 0.12]} />
          <meshStandardMaterial color="#c9d2cf" transparent opacity={0.55} />
        </mesh>
      ))}
      {shelve(batches).map(({ batch, shelf, x: at, width: share }) => {
        const height = (SHELF_STEP - 0.1) * fill(batch, targets[batch.ingredient_id])
        const on = highlight === batch.batch_id
        return (
          <mesh key={batch.batch_id}
            position={[(at - 0.5) * (inside - 0.06), BASE + (SHELVES - 1 - shelf) * SHELF_STEP + 0.02 + height / 2, 0.02]}
            onPointerOver={(e) => { e.stopPropagation(); onHover(batch) }}
            onPointerOut={() => onHover(null)}>
            <boxGeometry args={[(inside - 0.06) * share * 0.82, height, 0.5]} />
            <meshStandardMaterial color={on ? '#ffffff' : BATCH_COLOR[stateOf(batch).key]} roughness={0.7} />
          </mesh>
        )
      })}

      {[-1, 1].map((side) => <Door key={side} side={side} width={width / 2} open={fridge.door_open} />)}
    </group>
  )
}

/** Porta de vidro que roda na dobradiça do lado de fora. */
function Door({ side, width, open }) {
  const hinge = useRef(null)
  useFrame((_, delta) => {
    const goal = open ? side * 1.75 : 0
    hinge.current.rotation.y = still ? goal : MathUtils.damp(hinge.current.rotation.y, goal, 4, delta)
  })
  const height = HEIGHT - BASE
  return (
    <group ref={hinge} position={[side * width, BASE + height / 2, DEPTH / 2 + 0.03]}>
      <group position={[-side * width / 2, 0, 0]}>
        <mesh raycast={() => null}>
          <boxGeometry args={[width - 0.02, height, 0.03]} />
          <meshStandardMaterial color="#cfe6ea" transparent opacity={0.13} roughness={0.1} depthWrite={false} />
        </mesh>
        {[-1, 1].map((edge) => (
          <group key={edge}>
            <mesh position={[edge * (width / 2 - 0.035), 0, 0]}>
              <boxGeometry args={[0.05, height, 0.05]} /><meshStandardMaterial color={STEEL} metalness={0.5} roughness={0.4} />
            </mesh>
            <mesh position={[0, edge * (height / 2 - 0.025), 0]}>
              <boxGeometry args={[width - 0.02, 0.05, 0.05]} /><meshStandardMaterial color={STEEL} metalness={0.5} roughness={0.4} />
            </mesh>
          </group>
        ))}
        <mesh position={[-side * (width / 2 - 0.1), 0, 0.06]}>
          <boxGeometry args={[0.03, 0.6, 0.04]} /><meshStandardMaterial color="#c9ccc2" metalness={0.8} roughness={0.3} />
        </mesh>
      </group>
    </group>
  )
}

/** Ventoinha do compressor: roda quando está a trabalhar e fica vermelha numa avaria. */
function Fan({ running, broken, z }) {
  const blades = useRef(null)
  useFrame((_, delta) => { if (running && !still) blades.current.rotation.z -= delta * 9 })
  const color = broken ? '#dc3c3d' : running ? '#c5f36b' : '#62665b'
  return (
    <group position={[0, BASE / 2, z]}>
      <mesh><ringGeometry args={[0.135, 0.155, 40]} /><meshBasicMaterial color={color} /></mesh>
      <group ref={blades} position={[0, 0, 0.005]}>
        {[0, 1, 2].map((i) => (
          <mesh key={i} rotation={[0, 0, i * Math.PI / 3]}>
            <planeGeometry args={[0.25, 0.035]} /><meshBasicMaterial color={color} />
          </mesh>
        ))}
      </group>
    </group>
  )
}
